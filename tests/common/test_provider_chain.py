"""ProviderChain (PAI-BIP-010): order, readiness skipping, failure kinds, budget and the circuit breaker. No network."""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest

from pai.common.provider import ServiceProvider
from pai_providers import (
    FAILOVER_FAILURES,
    CircuitState,
    ProbeRateLimitedError,
    ProviderChain,
    ProviderError,
    ProviderFailure,
    ProviderProbes,
    ReadinessState,
    auto_readiness_warning,
    classify_http_error,
)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Fake(ServiceProvider):
    kind, family, env_group = "demo", "demo", "DEMO"

    def __init__(self, name: str, *, ops=("find",), needs_key=False, api_key=None, url=None, url_required=False):
        self.name, self.needs_key, self.api_key = name, needs_key, api_key
        self._ops, self._url = frozenset(ops), url
        self.required_urls = frozenset({"demo_url"}) if url_required else frozenset()
        self.calls = 0

    def operations(self) -> frozenset[str]:
        return self._ops

    def url_settings(self) -> dict[str, str | None]:
        return {"demo_url": self._url} if (self._url or self.required_urls) else {}


def chain(*providers, order=None, clock=None, timeout=5.0, cooldown=120.0):
    return ProviderChain(
        "demo",
        {p.name: p for p in providers},
        order or [p.name for p in providers],
        timeout_seconds=timeout,
        cooldown_seconds=cooldown,
        clock=clock or Clock(),
        wall_clock=lambda: datetime(2026, 12, 15, tzinfo=UTC),
    )


def script(**behaviour):
    """fn for chain.run: behaviour[name] is a value to return or an exception to raise."""

    async def fn(p):
        p.calls += 1
        b = behaviour[p.name]
        if isinstance(b, BaseException):
            raise b
        return b

    return fn


def fail(kind: ProviderFailure | None, msg: str = "boom") -> ProviderError:
    return ProviderError(msg, failure=kind)


async def test_first_ready_provider_answers_and_the_rest_are_not_called():
    a, b = Fake("a"), Fake("b")
    res = await chain(a, b).run("find", script(a={"x": 1}, b={"x": 2}))
    assert (res.value, res.provider, res.tried) == ({"x": 1}, "a", [])
    assert b.calls == 0


async def test_order_is_the_admins_not_the_registry_order():
    a, b = Fake("a"), Fake("b")
    res = await chain(a, b, order=["b", "a"]).run("find", script(a=1, b=2))
    assert res.provider == "b" and a.calls == 0


@pytest.mark.parametrize("kind", sorted(FAILOVER_FAILURES))
async def test_every_provider_failure_kind_fails_over(kind):
    a, b = Fake("a"), Fake("b")
    res = await chain(a, b).run("find", script(a=fail(kind, "a is down"), b="ok"))
    assert res.value == "ok" and res.provider == "b"
    assert res.tried_dicts() == [{"provider": "a", "failure": kind.value, "message": "a is down"}]


async def test_bad_request_and_request_errors_do_not_fail_over():
    for err in (fail(ProviderFailure.BAD_REQUEST, "bad input"), fail(None, "place not found")):
        a, b = Fake("a"), Fake("b")
        with pytest.raises(ProviderError) as e:
            await chain(a, b).run("find", script(a=err, b="ok"))
        assert e.value is err and b.calls == 0


async def test_a_valid_empty_answer_is_returned_not_failed_over():
    a, b = Fake("a"), Fake("b")
    res = await chain(a, b).run("find", script(a=[], b=["something"]))
    assert res.value == [] and res.provider == "a" and b.calls == 0


async def test_not_ready_and_unsupported_providers_are_skipped_without_a_call():
    nokey = Fake("paid", needs_key=True)
    nourl = Fake("selfhosted", url_required=True)
    badurl = Fake("odd", url="ftp://x")
    noop = Fake("small", ops=("other",))
    ok = Fake("free")
    res = await chain(nokey, nourl, badurl, noop, ok).run("find", script(free="yes"))
    assert res.provider == "free" and nokey.calls == nourl.calls == badurl.calls == noop.calls == 0
    assert [(s.provider, s.state) for s in res.skipped] == [
        ("paid", ReadinessState.MISSING_KEY),
        ("selfhosted", ReadinessState.MISSING_URL),
        ("odd", ReadinessState.INVALID_URL),
        ("small", ReadinessState.UNSUPPORTED),
    ]


async def test_needs_lists_every_operation_a_multi_step_operation_uses():
    geo_only = Fake("g", ops=("geocode",))
    both = Fake("b", ops=("geocode", "route"))
    res = await chain(geo_only, both).run("directions", script(g="x", b="y"), needs={"geocode", "route"})
    assert res.provider == "b" and geo_only.calls == 0


async def test_nothing_ready_names_every_provider_and_its_problem_but_never_a_key():
    paid = Fake("paid", needs_key=True)
    with pytest.raises(ProviderError) as e:
        await chain(paid).run("find", script())
    assert e.value.failure is ProviderFailure.NOT_CONFIGURED
    assert "paid: no API key: set DEMO__PAID_API_KEY in .env" in str(e.value)


async def test_all_failing_lists_what_was_tried():
    a, b = Fake("a"), Fake("b")
    with pytest.raises(ProviderError) as e:
        await chain(a, b).run(
            "find", script(a=fail(ProviderFailure.TIMEOUT, "A slow."), b=fail(ProviderFailure.SERVER_ERROR, "B 503."))
        )
    assert "a: A slow.; b: B 503." in str(e.value) and e.value.failure is ProviderFailure.SERVER_ERROR


async def test_the_time_budget_stops_the_chain_and_says_so():
    clock = Clock()
    a, b, c = Fake("a"), Fake("b"), Fake("c")

    async def fn(p):
        p.calls += 1
        clock.now += 6  # each attempt costs 6 s of a 2 x 5 s budget
        raise fail(ProviderFailure.TIMEOUT, f"{p.name} slow")

    with pytest.raises(ProviderError) as e:
        await chain(a, b, c, clock=clock, timeout=5).run("find", fn)
    assert (a.calls, b.calls, c.calls) == (1, 1, 0)
    assert "time budget was spent" in str(e.value)


async def test_an_attempt_that_hangs_is_cut_at_the_remaining_budget():
    a, b = Fake("a"), Fake("b")

    async def fn(p):
        p.calls += 1
        if p.name == "a":
            await asyncio.sleep(10)
        return "b answered"

    res = await chain(a, b, timeout=0.05).run("find", fn)
    assert res.provider == "b" and res.tried[0].failure is ProviderFailure.TIMEOUT


async def test_each_provider_is_tried_at_most_once_per_operation():
    a = Fake("a")
    with pytest.raises(ProviderError):
        await chain(a, order=["a", "a"]).run("find", script(a=fail(ProviderFailure.UNREACHABLE)))
    assert a.calls == 1


async def test_three_failures_in_a_minute_open_the_circuit_then_half_open_lets_one_through():
    clock = Clock()
    a, b = Fake("a"), Fake("b")
    ch = chain(a, b, clock=clock, cooldown=120)
    down = script(a=fail(ProviderFailure.SERVER_ERROR, "a 503"), b="b")
    for _ in range(3):
        await ch.run("find", down)
        clock.now += 10
    assert ch.circuit_state("a") is CircuitState.OPEN and a.calls == 3
    res = await ch.run("find", down)  # skipped while open: no call, no added latency
    assert a.calls == 3 and res.skipped[0].state is ReadinessState.COOLING_DOWN
    ready = {r.provider: r for r in ch.readiness()}["a"]
    assert ready.state is ReadinessState.COOLING_DOWN and ready.last_failure == "a 503" and ready.cooling_until
    clock.now += 121
    assert ch.circuit_state("a") is CircuitState.HALF_OPEN
    await ch.run("find", down)  # the one trial fails: open again at once
    assert a.calls == 4 and ch.circuit_state("a") is CircuitState.OPEN
    clock.now += 121
    res = await ch.run("find", script(a="a is back", b="b"))
    assert res.provider == "a" and ch.circuit_state("a") is CircuitState.CLOSED


async def test_failures_spread_over_more_than_a_minute_do_not_open_the_circuit():
    clock = Clock()
    a, b = Fake("a"), Fake("b")
    ch = chain(a, b, clock=clock)
    for _ in range(5):
        await ch.run("find", script(a=fail(ProviderFailure.UNREACHABLE), b="b"))
        clock.now += 31
    assert ch.circuit_state("a") is CircuitState.CLOSED


@pytest.mark.parametrize("kind", [ProviderFailure.RATE_LIMITED, ProviderFailure.AUTH])
async def test_rate_limited_and_rejected_key_open_the_circuit_at_once(kind):
    a, b = Fake("a"), Fake("b")
    ch = chain(a, b)
    await ch.run("find", script(a=fail(kind), b="b"))
    assert ch.circuit_state("a") is CircuitState.OPEN


async def test_configuration_failures_do_not_count_against_the_circuit():
    a, b = Fake("a"), Fake("b")
    ch = chain(a, b)
    for _ in range(5):
        await ch.run("find", script(a=fail(ProviderFailure.UNSUPPORTED), b="b"))
    assert ch.circuit_state("a") is CircuitState.CLOSED


async def test_a_new_chain_after_a_reload_starts_with_every_circuit_closed():
    a, b = Fake("a"), Fake("b")
    ch = chain(a, b)
    await ch.run("find", script(a=fail(ProviderFailure.RATE_LIMITED), b="b"))
    assert ch.circuit_state("a") is CircuitState.OPEN
    assert chain(a, b).circuit_state("a") is CircuitState.CLOSED  # what reconfigure() builds


async def test_run_on_pins_one_provider_and_never_fails_over():
    a, b = Fake("a"), Fake("b")
    ch = chain(a, b)
    with pytest.raises(ProviderError, match="a 503"):
        await ch.run_on("a", "find", script(a=fail(ProviderFailure.SERVER_ERROR, "a 503"), b="b"))
    assert b.calls == 0
    paid = Fake("paid", needs_key=True)
    with pytest.raises(ProviderError, match="cannot be used now"):
        await chain(paid, a).run_on("paid", "find", script(paid="x"))


def test_unknown_names_in_the_order_are_refused():
    with pytest.raises(ValueError, match="unknown demo provider"):
        chain(Fake("a"), order=["a", "zzz"])


def test_http_errors_map_to_failure_kinds():
    req = httpx.Request("GET", "http://example.invalid/")

    def status(code):
        return httpx.HTTPStatusError("x", request=req, response=httpx.Response(code, request=req))

    expected = {
        429: ProviderFailure.RATE_LIMITED,
        402: ProviderFailure.RATE_LIMITED,
        401: ProviderFailure.AUTH,
        403: ProviderFailure.AUTH,
        500: ProviderFailure.SERVER_ERROR,
        503: ProviderFailure.SERVER_ERROR,
        400: ProviderFailure.BAD_REQUEST,
        404: ProviderFailure.BAD_REQUEST,
        422: ProviderFailure.BAD_REQUEST,
        408: ProviderFailure.TIMEOUT,
    }
    for code, kind in expected.items():
        assert classify_http_error(status(code)) is kind, code
    assert classify_http_error(httpx.ReadTimeout("t", request=req)) is ProviderFailure.TIMEOUT
    assert classify_http_error(httpx.ConnectError("c", request=req)) is ProviderFailure.UNREACHABLE
    err = Fake("a").http_error(status(429))
    assert err.failure is ProviderFailure.RATE_LIMITED and err.fails_over and "HTTP 429" in str(err)


def test_readiness_never_shows_a_key_or_url_value():
    secret = Fake("paid", needs_key=True, api_key="SECRET-VALUE", url="http://user:pw@host/")
    r = secret.readiness()
    assert r.state is ReadinessState.READY and "SECRET" not in r.model_dump_json() and "pw@" not in r.model_dump_json()
    missing = Fake("paid", needs_key=True).readiness()
    assert missing.env_var == "DEMO__PAID_API_KEY" and missing.state is ReadinessState.MISSING_KEY


def test_the_auto_warning_appears_only_when_nothing_in_the_order_is_ready():
    ready, paid = Fake("a").readiness(), Fake("paid", needs_key=True).readiness()
    assert auto_readiness_warning("demo", [ready, paid]) is None
    msg = auto_readiness_warning("demo", [paid])
    assert msg and "every request will fail" in msg and "DEMO__PAID_API_KEY" in msg


async def test_a_probe_is_rate_limited_per_provider_and_reports_failures_as_results():
    clock = Clock()
    probes = ProviderProbes("demo", clock=clock)
    a, b = Fake("a"), Fake("b")

    async def down():
        raise fail(ProviderFailure.SERVER_ERROR, "a 503")

    r = await probes.run(a, down)
    assert not r.ok and r.failure is ProviderFailure.SERVER_ERROR and r.message == "a 503"
    with pytest.raises(ProbeRateLimitedError):
        await probes.run(a, down)

    async def up():
        return "answered"

    assert (await probes.run(b, up)).ok  # the limit is per provider
    clock.now += 61
    assert (await probes.run(a, up)).ok and probes.last["a"].ok
    nokey = await probes.run(Fake("paid", needs_key=True), up)
    assert not nokey.ok and nokey.failure is ProviderFailure.NOT_CONFIGURED  # no call without a key
