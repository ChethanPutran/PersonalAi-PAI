"""`ProviderChain`: try the READY providers of one family in order and fail over only on a provider failure.

* A per-provider circuit breaker (in memory, rebuilt with the chain) skips a provider that keeps failing:
  ``CIRCUIT_FAILURE_THRESHOLD`` failures within ``CIRCUIT_WINDOW_SECONDS``, or one 429 / refused key, open it for
  ``cooldown_seconds``; after that one trial request is let through (half open).
* Bounded: each provider at most once per operation, and ``CHAIN_BUDGET_TIMEOUTS x timeout_seconds`` in total.
* A valid answer, including an empty one, is never failed over; neither is an error without a failure kind or with
  ``BAD_REQUEST`` (the input is the problem).
* Quotas: a provider with a `ProviderQuota` is "metered". The chain counts every call it makes to it in a `QuotaLedger`
  BEFORE the call, skips one whose allowance is used up (``QUOTA_EXHAUSTED``, until it renews) and, with the
  ``weighted`` strategy, draws the metered providers' places in the order at random by their pace (calls left / time
  left), so each allowance lasts its whole period. Providers without a quota keep their place.
* Every run is one ``provider.chain`` trace span (``pai_trace``): order, strategy, ``answered_by``, ``tried``,
  ``skipped``, ``total_ms``.

Not here: which providers exist, their order and the family's operations (the application's services).
"""

from __future__ import annotations

import asyncio
import math
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict

from pai_providers.contract import CircuitState, Readiness, ReadinessState, ServiceProvider
from pai_providers.errors import CIRCUIT_FAILURES, OPEN_AT_ONCE_FAILURES, ProviderError, ProviderFailure
from pai_providers.quota import QuotaLedger, QuotaStatus
from pai_providers.settings import AutoStrategy, ProviderQuota
from pai_trace.tracer import get_tracer

CIRCUIT_FAILURE_THRESHOLD = 3  # failover errors ...
CIRCUIT_WINDOW_SECONDS = 60.0  # ... within this window open the circuit
CHAIN_BUDGET_TIMEOUTS = 2  # an operation may spend at most this many provider timeouts in total


class ChainAttempt(BaseModel):
    """One provider the chain tried and that failed for a provider reason (shown in results as `providers_tried`)."""

    model_config = ConfigDict(frozen=True)

    provider: str
    failure: ProviderFailure
    message: str


class ChainSkip(BaseModel):
    """One provider the chain did not try, and why."""

    model_config = ConfigDict(frozen=True)

    provider: str
    state: ReadinessState
    detail: str


@dataclass
class ChainResult[T]:
    """What answered: the value, the provider that produced it, and the failures before it (internal holder)."""

    value: T
    provider: str
    tried: list[ChainAttempt] = field(default_factory=list)
    skipped: list[ChainSkip] = field(default_factory=list)

    def tried_dicts(self) -> list[dict[str, str]]:
        """`providers_tried` as it goes into a capability result."""
        return [a.model_dump(mode="json") for a in self.tried]


@dataclass
class _Circuit:
    """One provider's breaker: recent failure times, until when it is open, whether a half-open trial is running."""

    failures: deque[float] = field(default_factory=deque)
    open_until: float | None = None
    opened_at_wall: datetime | None = None
    trial_running: bool = False
    last_failure: str | None = None
    last_failure_kind: ProviderFailure | None = None


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ProviderChain[P: ServiceProvider]:
    """Try one family's providers in order; fail over only on a provider failure.

    Bounded: each provider at most once per operation, and ``CHAIN_BUDGET_TIMEOUTS x timeout_seconds`` in total. State
    (the circuits) is in memory for this process; a settings reload builds a new chain, which resets it.
    """

    def __init__(
        self,
        family: str,
        providers: Mapping[str, P],
        order: Sequence[str],
        *,
        timeout_seconds: float,
        cooldown_seconds: float,
        error_class: type[ProviderError] = ProviderError,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = _utc_now,
        strategy: AutoStrategy = AutoStrategy.ORDERED,
        quotas: Mapping[str, ProviderQuota] | None = None,
        ledger: QuotaLedger | None = None,
        rng: random.Random | None = None,
    ) -> None:
        unknown = [n for n in order if n not in providers]
        if unknown:
            raise ValueError(f"unknown {family} provider(s) in the order: {', '.join(unknown)}")
        unknown = [n for n in (quotas or {}) if n not in providers]
        if unknown:
            raise ValueError(f"unknown {family} provider(s) in the quotas: {', '.join(unknown)}")
        self.family = family
        self.providers = dict(providers)
        self.order = list(dict.fromkeys(order))
        self.timeout_seconds = timeout_seconds
        self.cooldown_seconds = cooldown_seconds
        self.error_class = error_class
        self._clock = clock
        self._wall = wall_clock
        self._circuits: dict[str, _Circuit] = {n: _Circuit() for n in self.providers}
        self.strategy = strategy
        self.quotas = dict(quotas or {})
        # counts must outlive the chain (a reload builds a new one), so the owner passes its ledger in
        self.ledger = ledger if ledger is not None else QuotaLedger()
        self._rng = rng or random.Random()  # spreads load only; nothing secret depends on it

    # ---- circuit ----------------------------------------------------------------------------------------------------

    def circuit_state(self, name: str) -> CircuitState:
        """CLOSED, OPEN (cooling down) or HALF_OPEN (cooldown over, the next request tests it)."""
        c = self._circuits[name]
        if c.open_until is None:
            return CircuitState.CLOSED
        return CircuitState.OPEN if self._clock() < c.open_until else CircuitState.HALF_OPEN

    def _open(self, c: _Circuit) -> None:
        c.open_until = self._clock() + self.cooldown_seconds
        c.opened_at_wall = self._wall()
        c.failures.clear()

    def _record_failure(self, name: str, exc: ProviderError) -> None:
        c = self._circuits[name]
        c.last_failure, c.last_failure_kind = str(exc), exc.failure
        was_trial, c.trial_running = c.trial_running, False
        if exc.failure not in CIRCUIT_FAILURES:
            return
        now = self._clock()
        if was_trial or exc.failure in OPEN_AT_ONCE_FAILURES:
            self._open(c)
            return
        c.failures.append(now)
        while c.failures and now - c.failures[0] > CIRCUIT_WINDOW_SECONDS:
            c.failures.popleft()
        if len(c.failures) >= CIRCUIT_FAILURE_THRESHOLD:
            self._open(c)

    def _record_answer(self, name: str) -> None:
        """The provider answered (a result, or a valid error about the input): its circuit closes."""
        c = self._circuits[name]
        c.failures.clear()
        c.open_until, c.opened_at_wall, c.trial_running = None, None, False

    def _overlay(self, name: str, ready: Readiness) -> Readiness:
        c = self._circuits[name]
        state = self.circuit_state(name)
        update: dict[str, Any] = {
            "last_failure": c.last_failure,
            "last_failure_kind": c.last_failure_kind,
            "circuit": state,
        }
        cooling = state is CircuitState.OPEN or (state is CircuitState.HALF_OPEN and c.trial_running)
        if cooling and c.opened_at_wall is not None:
            until = c.opened_at_wall + timedelta(seconds=self.cooldown_seconds)
            update["cooling_until"] = until
            if ready.state is ReadinessState.READY:
                update["state"] = ReadinessState.COOLING_DOWN
                update["detail"] = f"skipped after repeated failures until {until.isoformat(timespec='seconds')}"
        quota = self.quotas.get(name)
        if quota is not None:
            status = self.ledger.status(name, quota)
            update["quota"] = status
            if update.get("state", ready.state) is ReadinessState.READY and not self.ledger.can_spend(name, quota):
                update["state"] = ReadinessState.QUOTA_EXHAUSTED
                update["detail"] = _quota_detail(status)
        return ready.model_copy(update=update)

    def attempt_order(self) -> list[str]:
        """The order one operation tries its providers in.

        ``ordered``: ``order`` as written. ``weighted``: the places the metered providers hold in ``order`` are refilled
        by a weighted draw without replacement (weight = the ledger's pace); a provider with no allowance left goes last
        (readiness skips it anyway). Unmetered providers never move, so "free first, paid by weight" is
        ``[duckduckgo, tavily, serper]`` and "paid by weight, free as the fallback" is ``[tavily, serper, duckduckgo]``.
        """
        if self.strategy is AutoStrategy.ORDERED:
            return list(self.order)
        slots = [i for i, n in enumerate(self.order) if n in self.quotas]
        metered = [self.order[i] for i in slots]

        def key(name: str) -> float:
            # Efraimidis-Spirakis weighted draw without replacement, in log form: u ** (1 / w) underflows to 0 for
            # pace weights (units per second, ~1e-4), log(u) / w stays finite. 1 - random() is in (0, 1].
            weight = self.ledger.weight(name, self.quotas[name])
            return math.log(1.0 - self._rng.random()) / weight if weight > 0 else -math.inf

        drawn = sorted(metered, key=key, reverse=True)
        out = list(self.order)
        for i, name in zip(slots, drawn, strict=True):
            out[i] = name
        return out

    async def _spend(self, name: str) -> bool:
        """Count one call to a metered provider BEFORE making it (a call that fails may still be billed).

        Returns False when the allowance ran out since readiness was read (another request took the last units).
        """
        quota = self.quotas.get(name)
        return quota is None or await self.ledger.record(name, quota)

    def readiness(self, operation: str | None = None) -> list[Readiness]:
        """Every provider of the family (the order first, then the rest), with its circuit state."""
        names = self.order + [n for n in self.providers if n not in self.order]
        return [self._overlay(n, self.providers[n].readiness(operation)) for n in names]

    def _ready_for(self, name: str, needs: Iterable[str]) -> Readiness:
        prov = self.providers[name]
        ready = prov.readiness()
        if ready.state is ReadinessState.READY:
            missing = [op for op in needs if op not in prov.operations()]
            if missing:
                ready = prov.readiness(missing[0])
        return self._overlay(name, ready)

    def _timed_out(self, name: str) -> ProviderError:
        err = self.error_class(f"The '{name}' {self.family} provider took too long.", failure=ProviderFailure.TIMEOUT)
        self._record_failure(name, err)
        return err

    # ---- calls ------------------------------------------------------------------------------------------------------

    async def run[T](
        self, operation: str, fn: Callable[[P], Awaitable[T]], *, needs: Iterable[str] | None = None
    ) -> ChainResult[T]:
        """Run ``fn`` on the first ready provider; on a failover error try the next.

        ``fn`` is the WHOLE operation (every call it needs on one provider), so a multi-step operation restarts on the
        next provider and never mixes two providers' answers. ``needs`` = the provider operations ``fn`` may use.

        Raises:
            ProviderError: the first non-failover error as is (the input is the problem, or a valid "not found"),
                or the family's error listing every provider tried / skipped when none answered.
        """
        wanted = list(needs) if needs is not None else [operation]
        start = self._clock()
        budget = CHAIN_BUDGET_TIMEOUTS * self.timeout_seconds
        tried: list[ChainAttempt] = []
        skipped: list[ChainSkip] = []
        budget_spent = False
        order = self.attempt_order()
        async with get_tracer().span(
            "provider.chain", family=self.family, operation=operation, order=order, strategy=self.strategy.value
        ) as span:
            try:
                for name in order:
                    ready = self._ready_for(name, wanted)
                    if ready.state is not ReadinessState.READY:
                        skipped.append(ChainSkip(provider=name, state=ready.state, detail=ready.detail))
                        continue
                    remaining = budget - (self._clock() - start)
                    if remaining <= 0:
                        budget_spent = True
                        break
                    circuit = self._circuits[name]
                    if not await self._spend(name):
                        used_up = self._ready_for(name, wanted)
                        skipped.append(ChainSkip(provider=name, state=used_up.state, detail=used_up.detail))
                        continue
                    if self.circuit_state(name) is CircuitState.HALF_OPEN:
                        circuit.trial_running = True
                    try:
                        value = await asyncio.wait_for(fn(self.providers[name]), timeout=remaining)
                    except TimeoutError:
                        err = self._timed_out(name)
                        tried.append(ChainAttempt(provider=name, failure=ProviderFailure.TIMEOUT, message=str(err)))
                        continue
                    except ProviderError as exc:
                        if exc.failure is None or not exc.fails_over:
                            self._record_answer(name)
                            span.set_attribute("answered_by", name)
                            span.set_attribute("stopped_on", exc.failure.value if exc.failure else "request_error")
                            raise
                        self._record_failure(name, exc)
                        tried.append(ChainAttempt(provider=name, failure=exc.failure, message=str(exc)))
                        continue
                    except BaseException:
                        circuit.trial_running = False
                        raise
                    self._record_answer(name)
                    span.set_attribute("answered_by", name)
                    return ChainResult(value, name, tried, skipped)
                raise self._exhausted(operation, tried, skipped, budget_spent)
            finally:
                span.set_attribute("tried", [a.model_dump(mode="json") for a in tried])
                span.set_attribute("skipped", [s.model_dump(mode="json") for s in skipped])
                span.set_attribute("total_ms", round((self._clock() - start) * 1000))

    async def run_on[T](self, name: str, operation: str, fn: Callable[[P], Awaitable[T]]) -> ChainResult[T]:
        """Run ``fn`` on ONE provider, without failover (an id only that provider understands).

        Raises:
            ProviderError: the provider is not ready or cooling down (NOT_CONFIGURED), or its own error.
        """
        ready = self._ready_for(name, [operation])
        async with get_tracer().span(
            "provider.chain", family=self.family, operation=operation, order=[name], pinned=True
        ) as span:
            if ready.state is not ReadinessState.READY:
                span.set_attribute("skipped", [{"provider": name, "state": ready.state.value}])
                raise self.error_class(
                    f"The '{name}' {self.family} provider that gave this id cannot be used now ({ready.detail}).",
                    failure=ProviderFailure.NOT_CONFIGURED,
                )
            if not await self._spend(name):
                raise self.error_class(
                    f"The '{name}' {self.family} provider that gave this id cannot be used now "
                    f"({self._ready_for(name, [operation]).detail}).",
                    failure=ProviderFailure.NOT_CONFIGURED,
                )
            if self.circuit_state(name) is CircuitState.HALF_OPEN:
                self._circuits[name].trial_running = True
            try:
                value = await asyncio.wait_for(fn(self.providers[name]), timeout=self.timeout_seconds)
            except TimeoutError:
                raise self._timed_out(name) from None
            except ProviderError as exc:
                if exc.fails_over:
                    self._record_failure(name, exc)
                else:
                    self._record_answer(name)
                raise
            self._record_answer(name)
            span.set_attribute("answered_by", name)
            return ChainResult(value, name)

    def _exhausted(
        self, operation: str, tried: list[ChainAttempt], skipped: list[ChainSkip], budget_spent: bool
    ) -> ProviderError:
        if not tried:
            details = "; ".join(f"{s.provider}: {s.detail}" for s in skipped) or "no provider in the order"
            return self.error_class(
                f"No {self.family} provider is ready for '{operation}' ({details}).",
                failure=ProviderFailure.NOT_CONFIGURED,
            )
        msg = f"No {self.family} provider could answer ({'; '.join(f'{a.provider}: {a.message}' for a in tried)})"
        if budget_spent:
            msg += "; the time budget was spent before the others were tried"
        return self.error_class(msg + ".", failure=tried[-1].failure)


def _quota_detail(status: QuotaStatus) -> str:
    used = f"used {status.used} of {status.limit}" + (f" (reserve {status.reserve})" if status.reserve else "")
    if status.resets_at is not None:
        return f"allowance {used}; renews {status.resets_at.date().isoformat()}"
    if status.expires is not None:
        return f"one-time credits {used}; they lapse after {status.expires.isoformat()}"
    return f"one-time credits {used}"


def auto_readiness_warning(family: str, ready_in_order: Sequence[Readiness]) -> str | None:
    """The warning to show for an auto order in which no provider is ready, else None."""
    if any(r.state is ReadinessState.READY for r in ready_in_order):
        return None
    details = "; ".join(f"{r.provider}: {r.detail}" for r in ready_in_order) or "the order is empty"
    return (
        f"No {family} provider in the auto order is ready, so every request will fail until one is set up ({details})."
    )


__all__ = [
    "CHAIN_BUDGET_TIMEOUTS",
    "CIRCUIT_FAILURE_THRESHOLD",
    "CIRCUIT_WINDOW_SECONDS",
    "ChainAttempt",
    "ChainResult",
    "ChainSkip",
    "ProviderChain",
    "auto_readiness_warning",
]
