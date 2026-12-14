"""Server-aware concurrency for the live tier runner (PAI-ORCH-033, section "Concurrency").

The runner plans many scenarios at once against one vLLM endpoint. ``--throttle-from-metrics`` reads the endpoint's
Prometheus ``/metrics`` (a read-only GET, no key) before and during a run and lets an AIMD controller move the number of
runs in flight inside ``[min, max]``: ``+2`` after a calm window (nothing waiting, no timeout), halve on a timeout burst
or when more than ``waiting_high`` requests queue. It assumes nothing about the server: it measures.

Pieces: ``parse_metrics`` (text -> ``ServerSample``), ``HttpMetricsSource`` (the GET), ``ConcurrencyController`` (pure,
tested with a fake source), ``Limiter`` (a semaphore whose limit can change) and ``watch`` (the sampling loop). The key
is never involved: ``/metrics`` needs none and nothing of the request headers is kept.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from typing import Protocol

from pydantic import BaseModel, Field

DEFAULT_MIN_CONCURRENCY = 4
DEFAULT_MAX_CONCURRENCY = 24
STEP_UP = 2
WAITING_HIGH = 4  # more requests queued than this: back off
TIMEOUT_BURST = 2  # this many timeouts between two samples: back off
CALM_SAMPLES = 3  # samples in a row with nothing waiting before one step up
SAMPLE_SECONDS = 5.0
METRICS_TIMEOUT_SECONDS = 3.0

RUNNING = ("vllm:num_requests_running",)
WAITING = ("vllm:num_requests_waiting",)
KV_CACHE = ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc")  # newer / older vLLM
QUEUE_SUM, QUEUE_COUNT = "vllm:request_queue_time_seconds_sum", "vllm:request_queue_time_seconds_count"
E2E_SUM, E2E_COUNT = "vllm:e2e_request_latency_seconds_sum", "vllm:e2e_request_latency_seconds_count"


class ServerSample(BaseModel, frozen=True):
    """What the endpoint reported at one moment. The ``*_sum`` / ``*_count`` pairs are cumulative since server start."""

    at: float = Field(default=0.0, description="seconds since the run started")
    running: float = 0.0
    waiting: float = 0.0
    kv_cache_usage: float | None = None  # 0..1
    queue_time_sum: float = 0.0
    queue_time_count: float = 0.0
    e2e_sum: float = 0.0
    e2e_count: float = 0.0
    concurrency: int | None = None  # the limit in force when the sample was taken (filled by ``watch``)


def metrics_url(llm_url: str) -> str:
    """``http://host:8001/v1`` -> ``http://host:8001/metrics``."""
    base = llm_url.rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return f"{base}/metrics"


def _value(raw: str) -> float | None:
    try:
        number = float(raw)
    except ValueError:
        return None
    return None if math.isnan(number) or math.isinf(number) else number


def parse_metrics(text: str, at: float = 0.0) -> ServerSample:
    """Read the vLLM gauges and counters from Prometheus text. Several label sets of one metric are added up (the KV
    cache takes the largest); a metric the server does not export stays 0 (``None`` for the cache)."""
    totals: dict[str, float] = {}
    kv: list[float] = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        head, _, tail = line.rpartition(" ")
        name = head.split("{", 1)[0]
        number = _value(tail)
        if number is None:
            continue
        if name in KV_CACHE:
            kv.append(number)
        else:
            totals[name] = totals.get(name, 0.0) + number
    return ServerSample(
        at=at,
        running=sum(totals.get(n, 0.0) for n in RUNNING),
        waiting=sum(totals.get(n, 0.0) for n in WAITING),
        kv_cache_usage=max(kv) if kv else None,
        queue_time_sum=totals.get(QUEUE_SUM, 0.0),
        queue_time_count=totals.get(QUEUE_COUNT, 0.0),
        e2e_sum=totals.get(E2E_SUM, 0.0),
        e2e_count=totals.get(E2E_COUNT, 0.0),
    )


class MetricsSource(Protocol):
    """Anything that can say how the endpoint is doing (a fake in the tests)."""

    async def read(self) -> ServerSample | None: ...


class HttpMetricsSource:
    """GET ``/metrics`` of the endpoint. Returns None when it cannot be read (the run goes on without throttling)."""

    def __init__(self, llm_url: str, clock: Callable[[], float] = time.monotonic) -> None:
        self.url = metrics_url(llm_url)
        self._clock = clock
        self._started = clock()

    def _fetch(self) -> str:
        request = urllib.request.Request(self.url, method="GET")
        with urllib.request.urlopen(request, timeout=METRICS_TIMEOUT_SECONDS) as response:
            return response.read().decode("utf-8", "replace")

    async def read(self) -> ServerSample | None:
        try:
            text = await asyncio.to_thread(self._fetch)
        except (urllib.error.URLError, OSError, ValueError):
            return None
        return parse_metrics(text, at=round(self._clock() - self._started, 1))


class ConcurrencyController:
    """AIMD on the number of runs in flight. Pure: ``step`` takes one sample and the timeouts seen since the last one."""

    def __init__(
        self,
        minimum: int = DEFAULT_MIN_CONCURRENCY,
        maximum: int = DEFAULT_MAX_CONCURRENCY,
        start: int | None = None,
        *,
        waiting_high: int = WAITING_HIGH,
        timeout_burst: int = TIMEOUT_BURST,
        calm_samples: int = CALM_SAMPLES,
    ) -> None:
        if minimum < 1 or maximum < minimum:
            raise ValueError(f"need 1 <= min <= max, got {minimum}..{maximum}")
        self.minimum, self.maximum = minimum, maximum
        self.limit = min(maximum, max(minimum, start if start is not None else minimum))
        self.waiting_high, self.timeout_burst, self.calm_samples = waiting_high, timeout_burst, calm_samples
        self._calm = 0

    def step(self, sample: ServerSample | None, timeouts: int = 0) -> int:
        """The new limit. Halve (not below the minimum) on a timeout burst or a long queue; +2 (not above the maximum)
        after ``calm_samples`` samples in a row with nothing waiting and no timeout; otherwise hold. No sample = hold,
        except that a timeout burst still halves."""
        if timeouts >= self.timeout_burst or (sample is not None and sample.waiting > self.waiting_high):
            self._calm = 0
            self.limit = max(self.minimum, self.limit // 2)
        elif sample is not None and sample.waiting == 0 and timeouts == 0:
            self._calm += 1
            if self._calm >= self.calm_samples:
                self._calm = 0
                self.limit = min(self.maximum, self.limit + STEP_UP)
        else:
            self._calm = 0
        return self.limit


class Limiter:
    """Like ``asyncio.Semaphore`` but the limit can change while runs are in flight (a lower limit takes effect as the
    runs now going finish). Also counts the timeouts the runs report, for the controller."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.active = 0
        self.peak = 0
        self._timeouts = 0
        self._cond = asyncio.Condition()

    async def __aenter__(self) -> Limiter:
        async with self._cond:
            await self._cond.wait_for(lambda: self.active < self.limit)
            self.active += 1
            self.peak = max(self.peak, self.active)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        async with self._cond:
            self.active -= 1
            self._cond.notify_all()

    async def set_limit(self, limit: int) -> None:
        async with self._cond:
            self.limit = limit
            self._cond.notify_all()

    def note_timeout(self) -> None:
        self._timeouts += 1

    def take_timeouts(self) -> int:
        taken, self._timeouts = self._timeouts, 0
        return taken


class ServerRecord(BaseModel):
    """What the JSON result keeps about the endpoint: the first and last sample, every sample taken and a summary."""

    url: str = ""
    readable: bool = False
    throttled: bool = False
    before: ServerSample | None = None
    after: ServerSample | None = None
    samples: list[ServerSample] = Field(default_factory=list)
    concurrency_min: int | None = None
    concurrency_max: int | None = None
    peak_running: float = 0.0
    peak_waiting: float = 0.0
    peak_kv_cache: float | None = None
    avg_queue_seconds: float | None = None  # over the run: delta of the queue-time sum / delta of its count
    avg_e2e_seconds: float | None = None

    def add(self, sample: ServerSample) -> None:
        """Keep one sample and update the summary."""
        if self.before is None:
            self.before = sample
        self.after = sample
        self.samples.append(sample)
        self.readable = True
        self.peak_running = max(self.peak_running, sample.running)
        self.peak_waiting = max(self.peak_waiting, sample.waiting)
        if sample.kv_cache_usage is not None:
            self.peak_kv_cache = max(self.peak_kv_cache or 0.0, sample.kv_cache_usage)
        if sample.concurrency is not None:
            self.concurrency_min = min(self.concurrency_min or sample.concurrency, sample.concurrency)
            self.concurrency_max = max(self.concurrency_max or sample.concurrency, sample.concurrency)
        if self.before is not None and self.after is not None:
            dq = self.after.queue_time_count - self.before.queue_time_count
            de = self.after.e2e_count - self.before.e2e_count
            self.avg_queue_seconds = (
                round((self.after.queue_time_sum - self.before.queue_time_sum) / dq, 2) if dq > 0 else None
            )
            self.avg_e2e_seconds = round((self.after.e2e_sum - self.before.e2e_sum) / de, 1) if de > 0 else None


async def sample_once(
    source: MetricsSource, record: ServerRecord, limiter: Limiter | None = None
) -> ServerSample | None:
    """Read the endpoint once and keep the sample (with the limit in force)."""
    sample = await source.read()
    if sample is not None:
        record.add(sample.model_copy(update={"concurrency": limiter.limit if limiter else None}))
    return sample


async def watch(
    source: MetricsSource,
    controller: ConcurrencyController | None,
    limiter: Limiter,
    record: ServerRecord,
    interval: float = SAMPLE_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Sample the endpoint every ``interval`` seconds until cancelled; with a controller, move the limiter's limit."""
    while True:
        await sleep(interval)  # `watching` took the first sample
        sample = await sample_once(source, record, limiter)
        if controller is not None:
            new = controller.step(sample, limiter.take_timeouts())
            if new != limiter.limit:
                await limiter.set_limit(new)


@contextlib.asynccontextmanager
async def watching(
    source: MetricsSource | None,
    controller: ConcurrencyController | None,
    limiter: Limiter,
    record: ServerRecord,
    interval: float = SAMPLE_SECONDS,
):
    """Run ``watch`` in the background for the duration of the block, with one sample before and one after."""
    if source is None:
        yield
        return
    await sample_once(source, record, limiter)
    task = asyncio.create_task(watch(source, controller, limiter, record, interval))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await sample_once(source, record, limiter)


__all__ = [
    "ConcurrencyController",
    "HttpMetricsSource",
    "Limiter",
    "MetricsSource",
    "ServerRecord",
    "ServerSample",
    "metrics_url",
    "parse_metrics",
    "sample_once",
    "watch",
    "watching",
]
