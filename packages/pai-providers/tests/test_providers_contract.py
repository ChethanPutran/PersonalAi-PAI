"""ServiceProvider: readiness and health never call the service; the key naming is the application's to choose."""

from __future__ import annotations

from typing import ClassVar

import httpx
import pytest
from providers_kit import Weather

from pai_providers import (
    ProbeRateLimitedError,
    ProviderError,
    ProviderFailure,
    ProviderProbes,
    ReadinessState,
    classify_http_error,
    classify_status,
)


def test_readiness_names_the_missing_key_variable_never_a_value() -> None:
    ready = Weather("paid", needs_key=True).readiness()
    assert ready.state is ReadinessState.MISSING_KEY and ready.env_var == "WEATHER_PAID_API_KEY"
    assert Weather("paid", needs_key=True, api_key="SECRET").readiness().state is ReadinessState.READY
    assert "SECRET" not in str(Weather("paid", needs_key=True, api_key="SECRET").health())


def test_an_application_sets_its_own_key_naming_and_wording() -> None:
    class AppWeather(Weather):
        key_env_template: ClassVar[str] = "MYAPP__{group}__{name}"

        def missing_key_message(self) -> str:
            return f"Add {self.key_env_var()} to the vault."

    p = AppWeather("paid", needs_key=True)
    assert p.key_env_var() == "MYAPP__WEATHER__PAID"
    try:
        p.check()
    except ProviderError as err:
        assert str(err) == "Add MYAPP__WEATHER__PAID to the vault." and err.failure is ProviderFailure.NOT_CONFIGURED
    else:
        raise AssertionError("check() should refuse a missing key")


def test_unsupported_operation_and_bad_url() -> None:
    class WithUrl(Weather):
        def url_settings(self) -> dict[str, str | None]:
            return {"base_url": "ftp://x"}

    assert Weather("a").readiness("history").state is ReadinessState.UNSUPPORTED
    assert WithUrl("a").readiness().state is ReadinessState.INVALID_URL


def test_http_failures_are_classified_and_described_without_the_url() -> None:
    req = httpx.Request("GET", "https://api.example.invalid/v1?key=abc")
    for code, kind in [
        (429, ProviderFailure.RATE_LIMITED),
        (403, ProviderFailure.AUTH),
        (503, ProviderFailure.SERVER_ERROR),
        (404, ProviderFailure.BAD_REQUEST),
    ]:
        assert classify_status(code) is kind
    err = Weather("a").http_error(httpx.ConnectError("no route", request=req))
    assert err.failure is ProviderFailure.UNREACHABLE and "abc" not in str(err) and "example" not in str(err)
    assert classify_http_error(httpx.ReadTimeout("slow", request=req)) is ProviderFailure.TIMEOUT
    assert ProviderError("x", failure=ProviderFailure.BAD_REQUEST).fails_over is False


async def test_a_probe_reports_a_failure_as_a_result_and_is_rate_limited() -> None:
    now = [0.0]
    probes = ProviderProbes("weather", clock=lambda: now[0])
    p = Weather("a")
    p.outcome = ProviderFailure.SERVER_ERROR
    result = await probes.run(p, lambda: p.forecast("Oslo"))
    assert not result.ok and result.failure is ProviderFailure.SERVER_ERROR and probes.last["a"] is result
    with pytest.raises(ProbeRateLimitedError):
        await probes.run(p, lambda: p.forecast("Oslo"))
    now[0] += 61
    p.outcome = "ok"
    assert (await probes.run(p, lambda: p.forecast("Oslo"))).ok
