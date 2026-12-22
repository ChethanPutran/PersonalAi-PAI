"""Test kit for the pai-providers tests: a fake provider family ("weather") and a manual clock. No network.

A uniquely named module, not ``conftest``: importing ``conftest`` from a test can pick up another directory's module.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from pai_providers import ProviderError, ProviderFailure, ServiceProvider

WALL = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)


class Clock:
    """A monotonic clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Weather(ServiceProvider):
    """A fake provider of a made-up "weather" family; ``outcome`` is what its next call does."""

    kind = "weather"
    family = "weather"
    env_group = "WEATHER"

    def __init__(self, name: str, *, needs_key: bool = False, api_key: str | None = None) -> None:
        self.name, self.needs_key, self.api_key = name, needs_key, api_key
        self.outcome: ProviderFailure | str | None = "ok"
        self.calls = 0

    def operations(self) -> frozenset[str]:
        return frozenset({"forecast"})

    async def forecast(self, city: str) -> str:
        self.calls += 1
        if self.outcome == "ok":
            return f"{self.name}: sunny in {city}"
        if self.outcome is None:
            raise ProviderError(f"no city called {city}")
        raise ProviderError(f"{self.name} failed", failure=ProviderFailure(self.outcome))


def forecast(city: str) -> Callable[[Weather], Awaitable[str]]:
    """The whole operation, as a chain runs it on one provider."""

    async def call(p: Weather) -> str:
        return await p.forecast(city)

    return call
