"""ProviderChain with a fake family: failover, no failover on the request's own errors, circuit and cooldown."""

from __future__ import annotations

import pytest
from providers_kit import WALL, Clock, Weather, forecast

from pai_providers import (
    CIRCUIT_FAILURE_THRESHOLD,
    CircuitState,
    ProviderChain,
    ProviderError,
    ProviderFailure,
    ReadinessState,
)
from pai_trace import EventKind, Tracer, TraceStore, get_tracer, set_tracer


def make(*providers: Weather, clock: Clock, cooldown: float = 120.0) -> ProviderChain[Weather]:
    return ProviderChain(
        "weather",
        {p.name: p for p in providers},
        [p.name for p in providers],
        timeout_seconds=5.0,
        cooldown_seconds=cooldown,
        clock=clock,
        wall_clock=lambda: WALL,
    )


async def test_a_provider_failure_fails_over_and_the_result_names_who_answered(clock: Clock) -> None:
    a, b = Weather("a"), Weather("b")
    a.outcome = ProviderFailure.SERVER_ERROR
    result = await make(a, b, clock=clock).run("forecast", forecast("Oslo"))
    assert result.value == "b: sunny in Oslo" and result.provider == "b"
    assert [(t.provider, t.failure) for t in result.tried] == [("a", ProviderFailure.SERVER_ERROR)]
    assert result.tried_dicts()[0]["failure"] == "server_error"


@pytest.mark.parametrize("outcome", [ProviderFailure.BAD_REQUEST, None])
async def test_an_error_about_the_request_is_raised_as_is_and_never_tries_the_next(
    clock: Clock, outcome: ProviderFailure | None
) -> None:
    a, b = Weather("a"), Weather("b")
    a.outcome = outcome
    with pytest.raises(ProviderError) as err:
        await make(a, b, clock=clock).run("forecast", forecast("Atlantis"))
    assert err.value.failure is outcome and b.calls == 0


async def test_a_provider_without_its_key_is_skipped_and_named(clock: Clock) -> None:
    paid, free = Weather("paid", needs_key=True), Weather("free")
    chain = make(paid, free, clock=clock)
    result = await chain.run("forecast", forecast("Rome"))
    assert result.provider == "free" and paid.calls == 0
    assert result.skipped[0].state is ReadinessState.MISSING_KEY
    assert "WEATHER_PAID_API_KEY" in result.skipped[0].detail  # the package's default naming, no app convention


async def test_when_every_provider_fails_the_error_lists_them_with_the_last_kind(clock: Clock) -> None:
    a, b = Weather("a"), Weather("b")
    a.outcome, b.outcome = ProviderFailure.UNREACHABLE, ProviderFailure.TIMEOUT
    with pytest.raises(ProviderError) as err:
        await make(a, b, clock=clock).run("forecast", forecast("Oslo"))
    assert err.value.failure is ProviderFailure.TIMEOUT
    assert "a failed" in str(err.value) and "b failed" in str(err.value)


async def test_repeated_failures_open_the_circuit_until_the_cooldown_then_one_trial(clock: Clock) -> None:
    a, b = Weather("a"), Weather("b")
    a.outcome = ProviderFailure.SERVER_ERROR
    chain = make(a, b, clock=clock, cooldown=120.0)
    for _ in range(CIRCUIT_FAILURE_THRESHOLD):
        await chain.run("forecast", forecast("Oslo"))
    assert chain.circuit_state("a") is CircuitState.OPEN and a.calls == CIRCUIT_FAILURE_THRESHOLD

    result = await chain.run("forecast", forecast("Oslo"))
    assert a.calls == CIRCUIT_FAILURE_THRESHOLD and result.skipped[0].state is ReadinessState.COOLING_DOWN

    clock.now += 121
    assert chain.circuit_state("a") is CircuitState.HALF_OPEN
    a.outcome = "ok"
    result = await chain.run("forecast", forecast("Oslo"))
    assert result.provider == "a" and chain.circuit_state("a") is CircuitState.CLOSED


async def test_one_rate_limit_opens_the_circuit_at_once(clock: Clock) -> None:
    a, b = Weather("a"), Weather("b")
    a.outcome = ProviderFailure.RATE_LIMITED
    chain = make(a, b, clock=clock)
    await chain.run("forecast", forecast("Oslo"))
    assert chain.circuit_state("a") is CircuitState.OPEN
    ready = chain.readiness()[0]
    assert ready.state is ReadinessState.COOLING_DOWN and ready.last_failure_kind is ProviderFailure.RATE_LIMITED


async def test_run_on_pins_one_provider_without_failover(clock: Clock) -> None:
    a, b = Weather("a"), Weather("b")
    b.outcome = ProviderFailure.SERVER_ERROR
    with pytest.raises(ProviderError):
        await make(a, b, clock=clock).run_on("b", "forecast", forecast("Oslo"))
    assert a.calls == 0


async def test_every_run_is_one_provider_chain_span(clock: Clock) -> None:
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store=store))
    a, b = Weather("a"), Weather("b")
    a.outcome = ProviderFailure.TIMEOUT
    async with get_tracer().start_trace("request", trace_id="t1"):
        await make(a, b, clock=clock).run("forecast", forecast("Oslo"))
    ends = [e for e in store.get_trace("t1") if e.name == "provider.chain" and e.kind == EventKind.SPAN_END]
    assert len(ends) == 1 and ends[0].attributes["answered_by"] == "b"
    assert [t["provider"] for t in ends[0].attributes["tried"]] == ["a"]
