"""Quota-aware auto mode (PAI-BIP-010 phase E): the usage ledger, used-up providers skipped, and the weighted order.

No network: providers are fakes, the wall clock and the random draw are fixed.
"""

import asyncio
import json
import random
from collections import Counter
from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from pai.common.provider import ProviderChain, ProviderError, ProviderFailure, ReadinessState, ServiceProvider
from pai.common.provider_quota import QuotaLedger
from pai.config.models.provider_order import AutoStrategy, ProviderQuota, QuotaPeriod
from pai.config.models.web_search import WebSearchConfig

DEC_16 = datetime(2026, 12, 16, 12, tzinfo=UTC)


class Wall:
    def __init__(self, now: datetime = DEC_16) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Fake(ServiceProvider):
    kind, family, env_group = "demo", "demo", "DEMO"

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls = 0

    def operations(self) -> frozenset[str]:
        return frozenset({"find"})


def chain(*names, quotas, ledger, strategy=AutoStrategy.WEIGHTED, seed=7, order=None):
    providers = {n: Fake(n) for n in names}
    return ProviderChain(
        "demo",
        providers,
        order or list(names),
        timeout_seconds=5.0,
        cooldown_seconds=120.0,
        strategy=strategy,
        quotas=quotas,
        ledger=ledger,
        rng=random.Random(seed),
        wall_clock=ledger._wall,
    )


async def answer(p):
    p.calls += 1
    return p.name


# ---- settings ----------------------------------------------------------------------------------------------------------


def test_quota_settings_are_validated():
    with pytest.raises(ValidationError, match="reserve must be smaller"):
        ProviderQuota(limit=10, reserve=10)
    with pytest.raises(ValidationError, match="only for period 'once'"):
        ProviderQuota(limit=10, period="month", expires="2027-01-01")
    with pytest.raises(ValidationError):
        ProviderQuota(limit=0)
    with pytest.raises(ValidationError, match="'auto' cannot have one"):
        WebSearchConfig(quotas={"auto": {"limit": 5}})
    with pytest.raises(ValidationError):
        WebSearchConfig(quotas={"tavily": {"limit": 5, "typo": 1}})
    cfg = WebSearchConfig(provider="auto", auto_strategy="weighted", quotas={"tavily": {"limit": 1000}})
    assert cfg.quota_map()["tavily"].period is QuotaPeriod.MONTH and cfg.auto_strategy is AutoStrategy.WEIGHTED
    assert WebSearchConfig().auto_strategy is AutoStrategy.ORDERED and WebSearchConfig().quotas == {}


# ---- ledger ------------------------------------------------------------------------------------------------------------


async def test_counts_renew_with_their_period_and_one_time_credits_never_do():
    wall = Wall()
    ledger = QuotaLedger(wall_clock=wall)
    month, day, once = (
        ProviderQuota(limit=10),
        ProviderQuota(limit=10, period="day"),
        ProviderQuota(limit=10, period="once"),
    )
    for name, q in (("m", month), ("d", day), ("o", once)):
        await ledger.record(name, q)
    assert (ledger.used("m", month), ledger.used("d", day), ledger.used("o", once)) == (1, 1, 1)
    wall.now = datetime(2026, 12, 17, 1, tzinfo=UTC)
    assert (ledger.used("m", month), ledger.used("d", day), ledger.used("o", once)) == (1, 0, 1)
    wall.now = datetime(2027, 1, 1, tzinfo=UTC)
    assert (ledger.used("m", month), ledger.used("o", once)) == (0, 1)
    await ledger.record("m", month)
    assert ledger.used("m", month) == 1  # a new period starts from the call that opened it


def test_status_reports_what_is_left_and_when_it_renews():
    ledger = QuotaLedger(wall_clock=Wall())
    s = ledger.status("t", ProviderQuota(limit=1000, reserve=20))
    assert (s.used, s.remaining, s.exhausted) == (0, 980, False)
    assert s.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
    assert ledger.status("t", ProviderQuota(limit=5, period="day")).resets_at == datetime(2026, 12, 17, tzinfo=UTC)
    assert ledger.status("t", ProviderQuota(limit=5, period="once")).resets_at is None


def test_lapsed_one_time_credits_are_exhausted():
    ledger = QuotaLedger(wall_clock=Wall())
    lapsed = ProviderQuota(limit=2500, period="once", expires=date(2026, 12, 1))
    assert ledger.status("s", lapsed).exhausted and ledger.weight("s", lapsed) == 0.0


async def test_cost_per_call_is_spent_and_a_call_that_does_not_fit_is_refused():
    ledger = QuotaLedger(wall_clock=Wall())
    q = ProviderQuota(limit=5, cost_per_call=2)
    await ledger.record("f", q)
    await ledger.record("f", q)
    assert ledger.used("f", q) == 4 and not ledger.can_spend("f", q) and ledger.weight("f", q) == 0.0


async def test_counts_survive_a_restart_in_their_file(tmp_path):
    path = tmp_path / "usage" / "web_search.json"
    q = ProviderQuota(limit=250)
    first = QuotaLedger(path, wall_clock=Wall())
    await first.record("serpapi", q)
    await first.record("serpapi", q)
    assert json.loads(path.read_text()) == {"serpapi": {"period_key": "2026-12", "used": 2}}
    assert QuotaLedger(path, wall_clock=Wall()).used("serpapi", q) == 2
    assert [p.name for p in path.parent.iterdir()] == ["web_search.json"]  # no temp file left behind


def test_an_unreadable_file_starts_from_zero(tmp_path):
    path = tmp_path / "web_search.json"
    path.write_text("{not json")
    assert QuotaLedger(path, wall_clock=Wall()).used("x", ProviderQuota(limit=3)) == 0


def test_the_weight_is_the_pace_left_for_the_period():
    ledger = QuotaLedger(wall_clock=Wall())
    seconds_left = (datetime(2027, 1, 1, tzinfo=UTC) - DEC_16).total_seconds()
    assert ledger.weight("t", ProviderQuota(limit=1000)) == pytest.approx(1000 / seconds_left)
    day = ProviderQuota(limit=100, period="day")
    assert ledger.weight("d", day) == pytest.approx(100 / (12 * 3600))  # half the day left: twice the pace


# ---- chain -------------------------------------------------------------------------------------------------------------


async def test_a_used_up_provider_is_skipped_and_shown_as_such():
    ledger = QuotaLedger(wall_clock=Wall())
    quota = ProviderQuota(limit=1)
    c = chain("paid", "free", quotas={"paid": quota}, ledger=ledger, strategy=AutoStrategy.ORDERED)
    assert (await c.run("find", answer)).provider == "paid"
    res = await c.run("find", answer)
    assert res.provider == "free" and res.skipped[0].state is ReadinessState.QUOTA_EXHAUSTED
    row = {r.provider: r for r in c.readiness()}["paid"]
    assert row.state is ReadinessState.QUOTA_EXHAUSTED and row.quota.used == 1
    assert "renews 2027-01-01" in row.detail
    assert {r.provider: r for r in c.readiness()}["free"].quota is None


async def test_a_failed_call_is_still_counted():
    ledger = QuotaLedger(wall_clock=Wall())
    quota = ProviderQuota(limit=10)
    c = chain("paid", "free", quotas={"paid": quota}, ledger=ledger, strategy=AutoStrategy.ORDERED)

    async def fn(p):
        if p.name == "paid":
            raise ProviderError("down", failure=ProviderFailure.SERVER_ERROR)
        return p.name

    assert (await c.run("find", fn)).provider == "free" and ledger.used("paid", quota) == 1


async def test_run_on_counts_and_refuses_a_used_up_provider():
    ledger = QuotaLedger(wall_clock=Wall())
    c = chain("paid", quotas={"paid": ProviderQuota(limit=1)}, ledger=ledger)
    await c.run_on("paid", "find", answer)
    with pytest.raises(ProviderError) as e:
        await c.run_on("paid", "find", answer)
    assert e.value.failure is ProviderFailure.NOT_CONFIGURED and "used 1 of 1" in str(e.value)


def test_ordered_strategy_never_moves_anything():
    ledger = QuotaLedger(wall_clock=Wall())
    quotas = {"a": ProviderQuota(limit=1), "b": ProviderQuota(limit=1000)}
    c = chain("a", "b", "free", quotas=quotas, ledger=ledger, strategy=AutoStrategy.ORDERED)
    assert {tuple(c.attempt_order()) for _ in range(50)} == {("a", "b", "free")}


def test_weighted_keeps_unmetered_places_and_draws_metered_ones_by_pace():
    ledger = QuotaLedger(wall_clock=Wall())
    quotas = {"tavily": ProviderQuota(limit=1000), "serpapi": ProviderQuota(limit=250)}
    c = chain("duckduckgo", "tavily", "serpapi", quotas=quotas, ledger=ledger, seed=1)
    orders = [tuple(c.attempt_order()) for _ in range(4000)]
    assert all(o[0] == "duckduckgo" for o in orders)  # free first stays first
    firsts = Counter(o[1] for o in orders)
    assert firsts["tavily"] / len(orders) == pytest.approx(0.8, abs=0.03)  # 1000 : 250


async def test_weighted_steers_away_from_a_provider_spent_faster_than_its_pace():
    ledger = QuotaLedger(wall_clock=Wall())
    quotas = {"a": ProviderQuota(limit=100), "b": ProviderQuota(limit=100)}
    for _ in range(90):
        await ledger.record("a", quotas["a"])
    c = chain("a", "b", quotas=quotas, ledger=ledger, seed=3)
    firsts = Counter(c.attempt_order()[0] for _ in range(4000))
    assert firsts["b"] / 4000 == pytest.approx(90 / 100, abs=0.03)  # 10 left vs 100 left


def test_weighted_puts_a_used_up_provider_last():
    ledger = QuotaLedger(wall_clock=Wall())
    quotas = {"gone": ProviderQuota(limit=3, period="once", expires=date(2026, 1, 1)), "ok": ProviderQuota(limit=3)}
    c = chain("gone", "ok", quotas=quotas, ledger=ledger)
    assert {tuple(c.attempt_order()) for _ in range(30)} == {("ok", "gone")}


def test_quotas_for_an_unknown_provider_are_refused():
    with pytest.raises(ValueError, match="in the quotas: nope"):
        chain("a", quotas={"nope": ProviderQuota(limit=1)}, ledger=QuotaLedger())


async def test_concurrent_requests_cannot_both_take_the_last_units():
    ledger = QuotaLedger(wall_clock=Wall())
    quota = ProviderQuota(limit=1)
    c = chain("paid", "free", quotas={"paid": quota}, ledger=ledger, strategy=AutoStrategy.ORDERED)
    results = await asyncio.gather(*(c.run("find", answer) for _ in range(5)))
    assert sorted(r.provider for r in results) == ["free", "free", "free", "free", "paid"]
    assert ledger.used("paid", quota) == 1


async def test_record_refuses_a_call_that_does_not_fit():
    ledger = QuotaLedger(wall_clock=Wall())
    quota = ProviderQuota(limit=3, cost_per_call=2)
    assert await ledger.record("f", quota) is True
    assert await ledger.record("f", quota) is False and ledger.used("f", quota) == 2


def test_the_weight_counts_calls_so_a_two_credit_search_gets_half_the_share():
    ledger = QuotaLedger(wall_clock=Wall())
    quotas = {"exa": ProviderQuota(limit=1000), "firecrawl": ProviderQuota(limit=1000, cost_per_call=2)}
    assert ledger.weight("firecrawl", quotas["firecrawl"]) == pytest.approx(ledger.weight("exa", quotas["exa"]) / 2)
    c = chain("exa", "firecrawl", quotas=quotas, ledger=ledger, seed=5)
    firsts = Counter(c.attempt_order()[0] for _ in range(6000))
    assert firsts["exa"] / 6000 == pytest.approx(2 / 3, abs=0.03)  # 1000 searches : 500 searches
