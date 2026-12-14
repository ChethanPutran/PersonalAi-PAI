"""The server-aware concurrency controller of the live tier runner (PAI-ORCH-033), offline with a fake metrics source."""

import asyncio

import pytest

from tests.planning.live.tiers import throttle
from tests.planning.live.tiers.throttle import (
    ConcurrencyController,
    Limiter,
    ServerRecord,
    ServerSample,
    metrics_url,
    parse_metrics,
)

PROM = """# HELP vllm:num_requests_running Number of requests in model execution batches.
# TYPE vllm:num_requests_running gauge
vllm:num_requests_running{engine="0",model_name="m"} 3.0
vllm:num_requests_waiting{engine="0",model_name="m"} 0.0
vllm:kv_cache_usage_perc{engine="0",model_name="m"} 0.24
vllm:request_queue_time_seconds_sum{engine="0",model_name="m"} 120.0
vllm:request_queue_time_seconds_count{engine="0",model_name="m"} 100.0
vllm:e2e_request_latency_seconds_sum{engine="0",model_name="m"} 3400.0
vllm:e2e_request_latency_seconds_count{engine="0",model_name="m"} 100.0
vllm:something_else 7
"""


def sample(waiting=0.0, running=3.0, at=0.0):
    return ServerSample(at=at, running=running, waiting=waiting)


def test_metrics_are_read_from_vllm_prometheus_text_and_the_url_drops_v1():
    s = parse_metrics(PROM, at=1.5)
    assert (s.running, s.waiting, s.kv_cache_usage, s.at) == (3.0, 0.0, 0.24, 1.5)
    assert s.queue_time_sum / s.queue_time_count == pytest.approx(1.2) and s.e2e_sum / s.e2e_count == pytest.approx(34)
    assert parse_metrics("vllm:gpu_cache_usage_perc 0.5\nvllm:num_requests_waiting NaN\n").kv_cache_usage == 0.5
    assert parse_metrics("").kv_cache_usage is None
    assert metrics_url("http://10.0.0.1:8001/v1") == "http://10.0.0.1:8001/metrics"
    assert (
        metrics_url("http://h:8001/v1/") == "http://h:8001/metrics"
        and metrics_url("http://h:8001") == "http://h:8001/metrics"
    )


def test_aimd_adds_two_after_a_calm_window_and_stops_at_the_maximum():
    c = ConcurrencyController(4, 8, start=4, calm_samples=3)
    assert [c.step(sample()) for _ in range(2)] == [4, 4]  # not calm long enough
    assert c.step(sample()) == 6  # third calm sample: +2
    assert [c.step(sample()) for _ in range(3)] == [6, 6, 8]
    assert [c.step(sample()) for _ in range(6)][-1] == 8  # never above the maximum


def test_aimd_halves_on_a_long_queue_or_a_timeout_burst_and_stops_at_the_minimum():
    c = ConcurrencyController(4, 24, start=16, calm_samples=2)
    assert c.step(sample(waiting=5)) == 8  # more than 4 waiting
    assert c.step(sample(waiting=4)) == 8  # 4 is tolerated but not calm: hold
    assert c.step(sample(), timeouts=2) == 4  # a burst of timeouts
    assert c.step(sample(waiting=9)) == 4  # floor
    assert c.step(sample(), timeouts=1) == 4  # one timeout is not a burst and not calm
    assert c.step(None, timeouts=3) == 4 and c.step(None) == 4
    c = ConcurrencyController(4, 24, start=12, calm_samples=2)
    c.step(sample())
    c.step(sample(waiting=1))  # something waiting resets the calm window
    assert c.step(sample()) == 12


def test_the_start_is_clamped_and_bad_limits_are_refused():
    assert ConcurrencyController(4, 24, start=100).limit == 24 and ConcurrencyController(4, 24, start=1).limit == 4
    with pytest.raises(ValueError):
        ConcurrencyController(8, 4)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_the_limiter_follows_a_changing_limit_and_counts_timeouts():
    async def scenario():
        limiter = Limiter(2)
        running = 0
        peak_seen = []
        gate = asyncio.Event()

        async def worker():
            nonlocal running
            async with limiter:
                running += 1
                peak_seen.append(running)
                await gate.wait()
                running -= 1

        tasks = [asyncio.create_task(worker()) for _ in range(5)]
        await asyncio.sleep(0.01)
        assert running == 2
        await limiter.set_limit(4)  # a higher limit lets waiting runs in at once
        await asyncio.sleep(0.01)
        assert running == 4
        gate.set()
        await asyncio.gather(*tasks)
        limiter.note_timeout()
        limiter.note_timeout()
        assert limiter.take_timeouts() == 2 and limiter.take_timeouts() == 0
        return max(peak_seen), limiter.peak

    assert run(scenario()) == (4, 4)  # never more than the limit in force, even with five waiting


class FakeSource:
    """Plays a list of samples (None = unreadable), then repeats the last one."""

    def __init__(self, *samples):
        self.samples, self.reads = list(samples), 0

    async def read(self):
        self.reads += 1
        return self.samples.pop(0) if len(self.samples) > 1 else self.samples[0]


def test_watch_samples_records_and_moves_the_limiter_with_a_fake_source():
    async def scenario():
        source = FakeSource(
            ServerSample(running=3, waiting=0, kv_cache_usage=0.2, queue_time_sum=10, queue_time_count=10, e2e_sum=300, e2e_count=10),
            sample(), sample(), sample(),
            sample(waiting=8),
            ServerSample(running=6, waiting=0, kv_cache_usage=0.4, queue_time_sum=40, queue_time_count=20, e2e_sum=900, e2e_count=20),
        )  # fmt: skip
        controller = ConcurrencyController(4, 24, start=8, calm_samples=3)
        limiter = Limiter(controller.limit)
        record = ServerRecord(url="http://x/metrics", throttled=True)
        slept = []

        async def sleep(seconds):
            slept.append(seconds)
            if len(slept) >= 5:
                raise asyncio.CancelledError

        await throttle.sample_once(source, record, limiter)  # the sample before
        with pytest.raises(asyncio.CancelledError):
            await throttle.watch(source, controller, limiter, record, 5.0, sleep)
        return record, limiter, slept

    record, limiter, slept = run(scenario())
    assert slept == [5.0] * 5 and record.readable and record.before.running == 3
    assert limiter.limit == 5  # 8, +2 after three calm samples (10), then halved by a queue of 8
    assert record.peak_waiting == 8 and record.concurrency_max >= record.concurrency_min


def test_an_unreadable_endpoint_leaves_the_limit_alone_and_is_recorded_as_such():
    async def scenario():
        controller = ConcurrencyController(4, 24, start=10)
        limiter = Limiter(10)
        record = ServerRecord()
        async with throttle.watching(FakeSource(None), controller, limiter, record, interval=0.001):
            await asyncio.sleep(0.01)
        return record, limiter

    record, limiter = run(scenario())
    assert not record.readable and limiter.limit == 10 and not record.samples


def test_the_record_summarizes_queue_time_and_latency_over_the_run_and_never_holds_a_key():
    record = ServerRecord(url="http://h:8001/metrics")
    record.add(
        ServerSample(
            queue_time_sum=10, queue_time_count=10, e2e_sum=100, e2e_count=10, kv_cache_usage=0.1, concurrency=4
        )
    )
    record.add(
        ServerSample(
            queue_time_sum=40,
            queue_time_count=20,
            e2e_sum=500,
            e2e_count=20,
            kv_cache_usage=0.3,
            running=9,
            waiting=2,
            concurrency=8,
        )
    )
    assert record.avg_queue_seconds == 3.0 and record.avg_e2e_seconds == 40.0
    assert (record.peak_running, record.peak_waiting, record.peak_kv_cache) == (9, 2, 0.3)
    assert (record.concurrency_min, record.concurrency_max) == (4, 8)
    assert "key" not in record.model_dump_json().lower() and "authorization" not in record.model_dump_json().lower()
