"""Allowances with a fake family: counted before each call, exhaustion skips the provider, a new period renews it."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from providers_kit import Clock, Weather, forecast
from pydantic import ValidationError

from pai_providers import (
    AutoStrategy,
    ProviderChain,
    ProviderQuota,
    QuotaLedger,
    QuotaPeriod,
    ReadinessState,
)


class Wall:
    """A wall clock the test moves by hand (the ledger's periods are UTC days / months)."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def make(
    *providers: Weather,
    quotas: dict[str, ProviderQuota],
    ledger: QuotaLedger,
    wall: Wall,
    strategy: AutoStrategy = AutoStrategy.ORDERED,
) -> ProviderChain[Weather]:
    return ProviderChain(
        "weather",
        {p.name: p for p in providers},
        [p.name for p in providers],
        timeout_seconds=5.0,
        cooldown_seconds=120.0,
        clock=Clock(),
        wall_clock=wall,
        quotas=quotas,
        ledger=ledger,
        strategy=strategy,
    )


async def test_a_used_up_allowance_is_skipped_until_the_next_day(tmp_path: Path) -> None:
    wall = Wall()
    ledger = QuotaLedger(tmp_path / "usage.json", wall_clock=wall)
    metered, free = Weather("metered"), Weather("free")
    chain = make(
        metered, free, quotas={"metered": ProviderQuota(limit=2, period=QuotaPeriod.DAY)}, ledger=ledger, wall=wall
    )

    for _ in range(2):
        assert (await chain.run("forecast", forecast("Oslo"))).provider == "metered"
    result = await chain.run("forecast", forecast("Oslo"))
    assert result.provider == "free" and metered.calls == 2
    assert result.skipped[0].state is ReadinessState.QUOTA_EXHAUSTED
    assert json.loads((tmp_path / "usage.json").read_text())["metered"]["used"] == 2  # survives a restart

    wall.now += timedelta(days=1)
    assert (await chain.run("forecast", forecast("Oslo"))).provider == "metered"


async def test_a_failed_call_still_counts_because_it_may_be_billed() -> None:
    wall = Wall()
    ledger = QuotaLedger(wall_clock=wall)
    quota = ProviderQuota(limit=5, cost_per_call=2)
    metered, free = Weather("metered"), Weather("free")
    metered.outcome = "server_error"
    await make(metered, free, quotas={"metered": quota}, ledger=ledger, wall=wall).run("forecast", forecast("Oslo"))
    assert ledger.used("metered", quota) == 2


async def test_reserve_and_lapsed_one_time_credits_leave_nothing_for_the_chain() -> None:
    wall = Wall()
    ledger = QuotaLedger(wall_clock=wall)
    lapsed = ProviderQuota(limit=100, period=QuotaPeriod.ONCE, expires=date(2026, 12, 1))
    assert ledger.status("p", lapsed).exhausted
    reserved = ProviderQuota(limit=10, reserve=9)
    assert ledger.status("p", reserved).remaining == 1
    assert await ledger.record("p", reserved) and not await ledger.record("p", reserved)


def test_the_weighted_strategy_moves_only_the_metered_providers() -> None:
    wall = Wall()
    ledger = QuotaLedger(wall_clock=wall)
    quotas = {"m1": ProviderQuota(limit=1000), "m2": ProviderQuota(limit=10)}
    chain = make(
        Weather("free"),
        Weather("m1"),
        Weather("m2"),
        quotas=quotas,
        ledger=ledger,
        wall=wall,
        strategy=AutoStrategy.WEIGHTED,
    )
    orders = [chain.attempt_order() for _ in range(200)]
    assert all(o[0] == "free" for o in orders)
    firsts = [o[1] for o in orders]
    assert firsts.count("m1") > firsts.count("m2")  # 100x the allowance left: drawn first far more often


def test_quota_settings_are_validated() -> None:
    with pytest.raises(ValidationError):
        ProviderQuota(limit=10, reserve=10)
    with pytest.raises(ValidationError):
        ProviderQuota(limit=10, period=QuotaPeriod.DAY, expires=date(2027, 1, 1))
