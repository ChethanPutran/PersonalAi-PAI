"""`ServiceProvider`, the base of every provider of an outside service, and its readiness snapshots.

A provider has a ``name``, says whether it ``needs_key``, and offers ``check()`` (a missing key says which variable to
set), ``health()`` and ``readiness()`` (snapshots that NEVER call the service: configured or not, which key / URL is
missing, what it can do) and ``describe_http_error()`` / ``http_error()`` (one wording and one failure kind for
"answered HTTP 503" / "could not be reached"), so a new provider only implements its operations.

Where the key lives is the application's convention: ``key_env_template`` (the variable name) and
``missing_key_message`` / ``missing_key_detail`` (the wording) are overridden by the application's own base class.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, ClassVar
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict

from pai_providers.errors import ProviderError, ProviderFailure, classify_http_error
from pai_providers.quota import QuotaStatus


@dataclass(frozen=True)
class ProviderHealth:
    """The active provider's configuration snapshot."""

    provider: str
    kind: str
    configured: bool
    needs_key: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        """The snapshot as a plain dict (for a JSON reply)."""
        return asdict(self)


class ReadinessState(StrEnum):
    """Whether a provider can be used, from configuration only (never a call)."""

    READY = "ready"  # everything it needs is configured
    MISSING_KEY = "missing_key"  # `env_var` names the variable to set (never its value)
    MISSING_URL = "missing_url"  # a required URL setting is empty
    INVALID_URL = "invalid_url"  # set but not an http(s) URL
    UNSUPPORTED = "unsupported"  # cannot do the operation asked about
    UNAVAILABLE = "unavailable"  # a local program, package or model it needs is not present
    COOLING_DOWN = "cooling_down"  # circuit open after repeated failures (`cooling_until`)
    QUOTA_EXHAUSTED = "quota_exhausted"  # its configured allowance is used up until it renews (`quota`)


class CircuitState(StrEnum):
    """A provider's circuit breaker in the chain."""

    CLOSED = "closed"  # used normally
    OPEN = "open"  # skipped until the cooldown ends
    HALF_OPEN = "half_open"  # cooldown over: the next request is let through to test it


class Readiness(BaseModel):
    """One provider's readiness, safe to show: names the key variable, never a key value or a full URL."""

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
    quota: QuotaStatus | None = None  # metered providers only (a chain with ``quotas``)


class ProviderMode(StrEnum):
    """How a family picks its provider."""

    AUTO = "auto"  # the chain over the configured order, with failover
    NAMED = "named"  # the one provider named in the settings


class ProviderFamilyView(BaseModel):
    """One family (or one kind / side of a family) for an operator view.

    Readiness only, never a key value; ``probe_allowed`` says whether the operator may start a live probe for it
    (families whose providers are paid per call usually offer none).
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
    kind = ""  # the word in messages ("search", "maps")
    family = ""  # the group of interchangeable providers this one belongs to ("web_search", "maps")
    env_group = ""  # the prefix of its key variable ("WEB_SEARCH")
    error_class: type[ProviderError] = ProviderError
    api_key: str | None = None
    #: url_settings() names that MUST be set for the provider to work
    required_urls: frozenset[str] = frozenset()
    #: the key variable's name; ``{group}`` = ``env_group``, ``{name}`` = ``name`` upper-cased
    key_env_template: ClassVar[str] = "{group}_{name}_API_KEY"

    def key_env_var(self) -> str:
        """The variable that holds this provider's key (its NAME, never its value)."""
        return self.key_env_template.format(group=self.env_group, name=self.name.upper()).lstrip("_")

    def missing_key_message(self) -> str:
        """What ``check()`` says when the key is missing (shown to the user)."""
        return f"The '{self.name}' {self.kind} provider has no API key. Set {self.key_env_var()}."

    def missing_key_detail(self) -> str:
        """The short readiness detail when the key is missing."""
        return f"no API key: set {self.key_env_var()}"

    def check(self) -> None:
        """Raise ``error_class`` (NOT_CONFIGURED) when the key the provider needs is missing."""
        if self.needs_key and not self.api_key:
            raise self.error_class(self.missing_key_message(), failure=ProviderFailure.NOT_CONFIGURED)

    def operations(self) -> frozenset[str]:
        """What this provider can do (the family's operation names)."""
        return frozenset()

    def unavailable_reason(self) -> str | None:
        """Why a provider that needs no key or URL still cannot run (a local program or model is missing), else None.

        Checked from the process's own state only (a file, a binary on PATH, a built engine); never a call.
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
            return make(ReadinessState.MISSING_KEY, self.missing_key_detail(), self.key_env_var())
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
        """One wording for an HTTP-level failure; never the URL, the key or the reply body."""
        if isinstance(exc, httpx.HTTPStatusError):
            return f"The '{self.name}' {self.kind} provider answered HTTP {exc.response.status_code}."
        return f"The '{self.name}' {self.kind} provider could not be reached ({type(exc).__name__})."

    def http_error(self, exc: httpx.HTTPError) -> ProviderError:
        """The family's error for an HTTP-level failure, with its failure kind."""
        return self.error_class(self.describe_http_error(exc), failure=classify_http_error(exc))


__all__ = [
    "CircuitState",
    "ProviderFamilyView",
    "ProviderHealth",
    "ProviderMode",
    "Readiness",
    "ReadinessState",
    "ServiceProvider",
]
