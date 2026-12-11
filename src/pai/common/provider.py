"""The contract every EXTERNAL-service provider shares (web search, maps, voice, generation; OCR and LLM adopt it next).

* `ProviderError`: the one error type; its message is safe to show the user (no key, no URL, no reply body).
* `ServiceProvider`: `name`, `needs_key`, `api_key`, `check()` (a missing key says where to set it), `health()`
  (a snapshot that never calls the service: configured or not, which key is missing) and `describe_http_error()` (one
  wording for "answered HTTP 503" / "could not be reached"), so a new provider only implements its operations.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional, Type

import httpx


class ProviderError(RuntimeError):
    """A provider could not do what was asked. The message is safe to show the user."""


@dataclass(frozen=True)
class ProviderHealth:
    provider: str
    kind: str
    configured: bool
    needs_key: bool
    detail: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ServiceProvider:
    name = ""
    needs_key = False
    kind = ""                                   # "search", "maps": the word in messages
    env_group = ""                              # "WEB_SEARCH", "MAPS": the .env prefix of its key
    error_class: Type[ProviderError] = ProviderError
    api_key: Optional[str] = None

    def check(self) -> None:
        if self.needs_key and not self.api_key:
            raise self.error_class(
                f"The '{self.name}' {self.kind} provider has no API key. Set it in .env "
                f"({self.env_group}__{self.name.upper()}_API_KEY) or pick another provider in Settings.")

    def health(self) -> ProviderHealth:
        """Configured or not. Never calls the service (a health check must not spend quota or leak a query)."""
        try:
            self.check()
        except ProviderError as exc:
            return ProviderHealth(self.name, self.kind, False, self.needs_key, str(exc))
        return ProviderHealth(self.name, self.kind, True, self.needs_key,
                              "ready" if not self.needs_key else "API key set")

    def describe_http_error(self, exc: httpx.HTTPError) -> str:
        if isinstance(exc, httpx.HTTPStatusError):
            return f"The '{self.name}' {self._label()} provider answered HTTP {exc.response.status_code}."
        return f"The '{self.name}' {self._label()} provider could not be reached ({type(exc).__name__})."

    def _label(self) -> str:
        return {"search": "search"}.get(self.kind, self.kind)


__all__ = ["ProviderError", "ProviderHealth", "ServiceProvider"]
