"""The contract every EXTERNAL-service provider shares (web search, maps, voice, generation; OCR and LLM adopt it next).

* `ProviderError`: the one error type; its message is safe to show the user (no key, no URL, no reply body). It carries a
  `ProviderFailure` kind when the failure is the PROVIDER's (unreachable, timeout, 5xx, 429, key rejected, missing key,
  operation not offered, unreadable reply, bad input); an error without a kind is about the request itself.
* `ServiceProvider`: `name`, `needs_key`, `api_key`, `check()` (a missing key says where to set it), `health()` and
  `readiness()` (snapshots that never call the service: configured or not, which key / URL is missing, what it can do) and
  `describe_http_error()` / `http_error()` (one wording and one failure kind for "answered HTTP 503" / "could not be
  reached"), so a new provider only implements its operations.
* `ProviderChain` (PAI-BIP-010, `provider: auto`): tries the READY providers of one family in the admin's order and fails
  over only on a provider failure; a per-provider circuit breaker (in memory, rebuilt on reload) skips a provider that keeps
  failing. A valid answer, including an empty one, is never failed over.
* Phase E (quota-aware auto): a provider with a ``ProviderQuota`` is "metered". The chain counts every call it makes to a
  metered provider in a `QuotaLedger`, skips one whose allowance is used up (`QUOTA_EXHAUSTED`, until it renews) and, with
  the ``weighted`` strategy, draws the metered providers' places in the order at random by their pace (units left / time
  left), so each allowance lasts its whole period. Providers without a quota keep the place the admin gave them.
* `ProviderProbes`: the admin's optional live probe (one real call, rate limited per provider). Its result never changes
  readiness or a circuit.

Not here: which providers exist, their order and the family's operations (the services in `pai.maps` / `pai.websearch`).
"""

from __future__ import annotations

import asyncio
import math
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict

from pai.common.provider_quota import QuotaLedger, QuotaStatus
from pai.config.models.provider_order import AutoStrategy, ProviderQuota
from pai.observability.tracer import get_tracer


class ProviderFailure(StrEnum):
    """Why a provider failed. Every kind but ``BAD_REQUEST`` fails over to the next provider in ``auto``."""

    UNREACHABLE = "unreachable"  # connection error, DNS
    TIMEOUT = "timeout"  # read / connect timeout, or the chain's time budget
    SERVER_ERROR = "server_error"  # HTTP 5xx
    RATE_LIMITED = "rate_limited"  # HTTP 429, quota used up: opens the circuit at once
    AUTH = "auth"  # HTTP 401 / 403, key rejected: opens the circuit at once
    NOT_CONFIGURED = "not_configured"  # missing key or URL
    UNSUPPORTED = "unsupported"  # the provider does not offer this operation
    BAD_REPLY = "bad_reply"  # the reply could not be read
    BAD_REQUEST = "bad_request"  # HTTP 400 / 404 / 422 for THIS input: another provider would only spend quota


#: kinds that make the chain try the next provider
FAILOVER_FAILURES = frozenset(set(ProviderFailure) - {ProviderFailure.BAD_REQUEST})
#: kinds that count against a provider's circuit (configuration problems are skipped by readiness instead)
CIRCUIT_FAILURES = frozenset(
    {
        ProviderFailure.UNREACHABLE,
        ProviderFailure.TIMEOUT,
        ProviderFailure.SERVER_ERROR,
        ProviderFailure.RATE_LIMITED,
        ProviderFailure.AUTH,
        ProviderFailure.BAD_REPLY,
    }
)
#: kinds that open the circuit on the first occurrence (the provider asked us to stop, or our key is refused)
OPEN_AT_ONCE_FAILURES = frozenset({ProviderFailure.RATE_LIMITED, ProviderFailure.AUTH})

CIRCUIT_FAILURE_THRESHOLD = 3  # failover errors ...
CIRCUIT_WINDOW_SECONDS = 60.0  # ... within this window open the circuit
CHAIN_BUDGET_TIMEOUTS = 2  # an operation may spend at most this many provider timeouts in total
PROBE_MIN_INTERVAL_SECONDS = 60.0  # one live probe per provider per minute

_HTTP_TOO_MANY_REQUESTS = 429
_HTTP_PAYMENT_REQUIRED = 402  # some APIs answer this when the plan's quota is used up
_HTTP_REQUEST_TIMEOUT = 408
_HTTP_AUTH = frozenset({401, 403})
_HTTP_SERVER_ERROR_MIN = 500


class ProviderError(RuntimeError):
    """A provider could not do what was asked. The message is safe to show the user.

    ``failure`` is the provider-side reason (None = the request itself is the problem, or a valid "nothing found").
    """

    def __init__(self, message: str = "", *, failure: ProviderFailure | None = None) -> None:
        super().__init__(message)
        self.failure = failure

    @property
    def fails_over(self) -> bool:
        """True when another provider might answer the same request."""
        return self.failure in FAILOVER_FAILURES


def classify_status(code: int) -> ProviderFailure:
    """The failure kind of an HTTP error status (400 and above) a provider answered."""
    if code in (_HTTP_TOO_MANY_REQUESTS, _HTTP_PAYMENT_REQUIRED):
        return ProviderFailure.RATE_LIMITED
    if code in _HTTP_AUTH:
        return ProviderFailure.AUTH
    if code == _HTTP_REQUEST_TIMEOUT:
        return ProviderFailure.TIMEOUT
    if code >= _HTTP_SERVER_ERROR_MIN:
        return ProviderFailure.SERVER_ERROR
    return ProviderFailure.BAD_REQUEST


def classify_http_error(exc: httpx.HTTPError) -> ProviderFailure:
    """The failure kind of an HTTP-level error (status or transport)."""
    if isinstance(exc, httpx.HTTPStatusError):
        return classify_status(exc.response.status_code)
    if isinstance(exc, httpx.TimeoutException):
        return ProviderFailure.TIMEOUT
    if isinstance(exc, httpx.DecodingError):
        return ProviderFailure.BAD_REPLY
    return ProviderFailure.UNREACHABLE


@dataclass(frozen=True)
class ProviderHealth:
    """The active provider's configuration snapshot (the `providers` list of `GET /admin/providers`)."""

    provider: str
    kind: str
    configured: bool
    needs_key: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class ReadinessState(StrEnum):
    """Whether a provider can be used, from configuration only (never a call)."""

    READY = "ready"  # everything it needs is configured
    MISSING_KEY = "missing_key"  # `env_var` names the .env variable to set (never its value)
    MISSING_URL = "missing_url"  # e.g. searxng without searxng_url
    INVALID_URL = "invalid_url"  # set but not an http(s) URL
    UNSUPPORTED = "unsupported"  # cannot do the operation asked about
    UNAVAILABLE = "unavailable"  # a local program, package or model it needs is not present (OCR, voice engines)
    COOLING_DOWN = "cooling_down"  # circuit open after repeated failures (`cooling_until`)
    QUOTA_EXHAUSTED = "quota_exhausted"  # its configured allowance is used up until it renews (`quota`)


class CircuitState(StrEnum):
    """A provider's circuit breaker in the chain."""

    CLOSED = "closed"  # used normally
    OPEN = "open"  # skipped until the cooldown ends
    HALF_OPEN = "half_open"  # cooldown over: the next request is let through to test it


class Readiness(BaseModel):
    """One provider's readiness, safe to show: names the .env variable, never a key value or a full URL."""

    model_config = ConfigDict(frozen=True)

    provider: str
    family: str
    state: ReadinessState
    needs_key: bool
    env_var: str | None = None
    operations: list[str]
    detail: str
    last_failure: str | None = None
    last_failure_kind: ProviderFailure | None = None
    circuit: CircuitState = CircuitState.CLOSED
    cooling_until: datetime | None = None
    quota: QuotaStatus | None = None  # metered providers only (auto mode with ``quotas``)


class ProviderMode(StrEnum):
    """How a family picks its provider."""

    AUTO = "auto"  # the chain over the admin's order, with failover
    NAMED = "named"  # the one provider named in the settings


class ProviderFamilyView(BaseModel):
    """One family (or one kind / side of a family: ``generation.image``, ``voice.text_to_speech``) for the admin view.

    Readiness only, never a key value; ``probe_allowed`` says whether the admin may start a live probe for it (families
    whose providers are paid per call, such as generation, offer none).
    """

    model_config = ConfigDict(frozen=True)

    family: str
    mode: ProviderMode
    active: str | None = None
    order: list[str]
    providers: list[Readiness]
    probe_allowed: bool = False


def _is_http_url(value: str) -> bool:
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


class ServiceProvider:
    """Base of every provider of an outside service; subclasses add their operations."""

    name = ""
    needs_key = False
    kind = ""  # "search", "maps": the word in messages
    family = ""  # "web_search", "maps": the config section / plugin family
    env_group = ""  # "WEB_SEARCH", "MAPS": the .env prefix of its key
    error_class: type[ProviderError] = ProviderError
    api_key: str | None = None
    #: url_settings() names that MUST be set for the provider to work
    required_urls: frozenset[str] = frozenset()

    def key_env_var(self) -> str:
        """The .env variable that holds this provider's key."""
        return f"{self.env_group}__{self.name.upper()}_API_KEY"

    def check(self) -> None:
        """Raise ``error_class`` (NOT_CONFIGURED) when the key the provider needs is missing."""
        if self.needs_key and not self.api_key:
            raise self.error_class(
                f"The '{self.name}' {self.kind} provider has no API key. Set it in .env "
                f"({self.key_env_var()}) or pick another provider in Settings.",
                failure=ProviderFailure.NOT_CONFIGURED,
            )

    def operations(self) -> frozenset[str]:
        """What this provider can do (maps caps / search kinds)."""
        return frozenset()

    def unavailable_reason(self) -> str | None:
        """Why a provider that needs no key or URL still cannot run (a local program or model is missing), else None.

        Checked from the server's own state only (a file, a binary on PATH, a built engine); never a call.
        """
        return None

    def url_settings(self) -> dict[str, str | None]:
        """Setting name -> configured URL, for the URLs this provider uses (checked for scheme only)."""
        return {}

    def health(self) -> ProviderHealth:
        """Configured or not. Never calls the service (a health check must not spend quota or leak a query)."""
        try:
            self.check()
        except ProviderError as exc:
            return ProviderHealth(self.name, self.kind, False, self.needs_key, str(exc))
        return ProviderHealth(
            self.name, self.kind, True, self.needs_key, "ready" if not self.needs_key else "API key set"
        )

    def readiness(self, operation: str | None = None) -> Readiness:
        """What the provider needs and whether it has it, for ``operation`` when given. Never calls the service."""
        ops = sorted(self.operations())

        def make(state: ReadinessState, detail: str, env_var: str | None = None) -> Readiness:
            return Readiness(
                provider=self.name,
                family=self.family,
                state=state,
                needs_key=self.needs_key,
                env_var=env_var,
                operations=ops,
                detail=detail,
            )

        if self.needs_key and not self.api_key:
            env = self.key_env_var()
            return make(ReadinessState.MISSING_KEY, f"no API key: set {env} in .env", env)
        for setting, url in self.url_settings().items():
            if not url:
                if setting in self.required_urls:
                    return make(ReadinessState.MISSING_URL, f"needs {setting} in Settings")
            elif not _is_http_url(url):
                return make(ReadinessState.INVALID_URL, f"{setting} is not an http(s) URL")
        missing = self.unavailable_reason()
        if missing:
            return make(ReadinessState.UNAVAILABLE, missing)
        if operation is not None and operation not in self.operations():
            return make(ReadinessState.UNSUPPORTED, f"cannot do '{operation}'")
        return make(ReadinessState.READY, "API key set" if self.needs_key else "ready")

    def describe_http_error(self, exc: httpx.HTTPError) -> str:
        if isinstance(exc, httpx.HTTPStatusError):
            return f"The '{self.name}' {self._label()} provider answered HTTP {exc.response.status_code}."
        return f"The '{self.name}' {self._label()} provider could not be reached ({type(exc).__name__})."

    def http_error(self, exc: httpx.HTTPError) -> ProviderError:
        """The family's error for an HTTP-level failure, with its failure kind."""
        return self.error_class(self.describe_http_error(exc), failure=classify_http_error(exc))

    def _label(self) -> str:
        return {"search": "search"}.get(self.kind, self.kind)


# ---------------------------------------------------------------------------------------------------------------- chain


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
    """Try one family's providers in order; fail over only on a provider failure (PAI-BIP-010 section 4.4).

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
    """The Settings warning for ``provider: auto`` when no provider in the order is ready, else None."""
    if any(r.state is ReadinessState.READY for r in ready_in_order):
        return None
    details = "; ".join(f"{r.provider}: {r.detail}" for r in ready_in_order) or "the order is empty"
    return (
        f"No {family} provider in the auto order is ready, so every request will fail until one is set up ({details})."
    )


# ---------------------------------------------------------------------------------------------------------------- probe


class ProbeResult(BaseModel):
    """The outcome of one admin-started live probe. Shown next to readiness; never changes it."""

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
    """Admin probes of one family: rate limit per provider and the last result of each (in memory)."""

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


__all__ = [
    "CIRCUIT_FAILURES",
    "FAILOVER_FAILURES",
    "ChainAttempt",
    "ChainResult",
    "ChainSkip",
    "CircuitState",
    "ProbeRateLimitedError",
    "ProbeResult",
    "ProviderChain",
    "ProviderError",
    "ProviderFailure",
    "ProviderFamilyView",
    "ProviderHealth",
    "ProviderMode",
    "ProviderProbes",
    "Readiness",
    "ReadinessState",
    "ServiceProvider",
    "auto_readiness_warning",
    "classify_http_error",
    "classify_status",
]
