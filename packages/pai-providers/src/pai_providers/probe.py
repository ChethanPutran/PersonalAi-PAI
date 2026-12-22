"""Operator-started live probes: one real call per provider, rate limited, the last result kept in memory.

A probe's result is shown next to readiness and never changes readiness or a circuit.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict

from pai_providers.contract import ServiceProvider
from pai_providers.errors import ProviderError, ProviderFailure

PROBE_MIN_INTERVAL_SECONDS = 60.0  # one live probe per provider per minute


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ProbeResult(BaseModel):
    """The outcome of one operator-started live probe. Shown next to readiness; never changes it."""

    model_config = ConfigDict(frozen=True)

    family: str
    provider: str
    ok: bool
    failure: ProviderFailure | None = None
    message: str
    latency_ms: int
    at: datetime


class ProbeRateLimitedError(RuntimeError):
    """A probe of this provider ran less than ``PROBE_MIN_INTERVAL_SECONDS`` ago."""

    def __init__(self, provider: str, retry_after_seconds: int) -> None:
        super().__init__(
            f"The '{provider}' provider was probed less than a minute ago; try again in {retry_after_seconds} s."
        )
        self.retry_after_seconds = retry_after_seconds


class ProviderProbes:
    """Live probes of one family: rate limit per provider and the last result of each (in memory)."""

    def __init__(
        self,
        family: str,
        *,
        min_interval_seconds: float = PROBE_MIN_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.family = family
        self.min_interval_seconds = min_interval_seconds
        self._clock = clock
        self._wall = wall_clock
        self._started: dict[str, float] = {}
        self.last: dict[str, ProbeResult] = {}

    async def run(self, provider: ServiceProvider, call: Callable[[], Awaitable[object]]) -> ProbeResult:
        """Make ONE real call through ``call`` and report it (a provider error is a result, not an exception).

        Raises:
            ProbeRateLimitedError: this provider was probed within the last minute.
        """
        now = self._clock()
        before = self._started.get(provider.name)
        if before is not None and now - before < self.min_interval_seconds:
            raise ProbeRateLimitedError(provider.name, max(1, round(self.min_interval_seconds - (now - before))))
        self._started[provider.name] = now
        ok, failure, message = True, None, "answered"
        try:
            provider.check()
            await call()
        except ProviderError as exc:
            ok, failure, message = False, exc.failure, str(exc)
        result = ProbeResult(
            family=self.family,
            provider=provider.name,
            ok=ok,
            failure=failure,
            message=message,
            latency_ms=round((self._clock() - now) * 1000),
            at=self._wall(),
        )
        self.last[provider.name] = result
        return result


__all__ = ["PROBE_MIN_INTERVAL_SECONDS", "ProbeRateLimitedError", "ProbeResult", "ProviderProbes"]
