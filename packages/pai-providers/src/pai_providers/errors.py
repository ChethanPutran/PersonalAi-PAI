"""The one provider error type and the failure kinds that decide failover.

A `ProviderError` message is safe to show the user (no key, no URL, no reply body). It carries a `ProviderFailure` kind
when the failure is the PROVIDER's (unreachable, timeout, 5xx, 429, key rejected, missing key, operation not offered,
unreadable reply, bad input); an error without a kind is about the request itself and never fails over.
"""

from __future__ import annotations

from enum import StrEnum

import httpx


class ProviderFailure(StrEnum):
    """Why a provider failed. Every kind but ``BAD_REQUEST`` fails over to the next provider in a chain."""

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


__all__ = [
    "CIRCUIT_FAILURES",
    "FAILOVER_FAILURES",
    "OPEN_AT_ONCE_FAILURES",
    "ProviderError",
    "ProviderFailure",
    "classify_http_error",
    "classify_status",
]
