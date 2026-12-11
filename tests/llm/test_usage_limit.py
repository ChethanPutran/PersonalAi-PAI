"""The per-account limit: precedence (account > server default > none), the exact boundary, the router refusing
the call, and that system work (no user) is never limited."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from pai.llm.cost import CostTracker, current_user
from pai.llm.limits import UsageGuard, UsageLimitExceeded
from pai.llm.router import LLMRouter
from pai.storage.models import UserModel


def now_ts():
    return datetime.now(tz=timezone.utc).timestamp()


def spend(tracker, user, usd):
    tracker.record(provider="p", model="m", prompt_tokens=10, completion_tokens=10, total_tokens=20,
                   cost_usd=usd, cost_source="configured", user_id=user)


async def add_user(sf, uid, limit=None):
    async with sf() as s:
        s.add(UserModel(id=uid, email=f"{uid}@x.io", hashed_password="x", usage_limit_usd=limit))
        await s.commit()


@pytest.mark.asyncio
async def test_no_limit_means_unlimited(session_factory):
    await add_user(session_factory, "u1")
    t = CostTracker()
    spend(t, "u1", 1000)
    g = UsageGuard(t, session_factory)
    st = await g.status("u1")
    assert st["unlimited"] and st["limit_usd"] is None and st["limit_source"] == "none" and not st["exceeded"]
    assert st["percent"] is None and st["remaining_usd"] is None and st["used_usd"] == 1000
    await g.check("u1")                                       # does not raise


@pytest.mark.asyncio
async def test_account_limit_beats_the_default_and_the_boundary_is_inclusive(session_factory):
    await add_user(session_factory, "own", limit=2.0)
    await add_user(session_factory, "plain")
    t = CostTracker()
    g = UsageGuard(t, session_factory, default_limit_usd=10.0)
    assert await g.limit_for("own") == (2.0, "account")
    assert await g.limit_for("plain") == (10.0, "default")
    spend(t, "own", 1.99)
    await g.check("own")
    spend(t, "own", 0.01)                                     # exactly at the limit: refused
    with pytest.raises(UsageLimitExceeded) as e:
        await g.check("own")
    assert "reached your usage limit" in str(e.value) and e.value.limit_usd == 2.0
    st = await g.status("own")
    assert st["exceeded"] and st["remaining_usd"] == 0 and st["percent"] == 100.0
    spend(t, "plain", 9.0)
    await g.check("plain")                                    # the other account is unaffected


@pytest.mark.asyncio
async def test_a_zero_limit_blocks_the_account_and_none_clears_it(session_factory):
    await add_user(session_factory, "z", limit=0.0)
    g = UsageGuard(CostTracker(), session_factory)
    with pytest.raises(UsageLimitExceeded):
        await g.check("z")
    async with session_factory() as s:
        u = await s.get(UserModel, "z")
        u.usage_limit_usd = None
        await s.commit()
    g.invalidate("z")                                         # what the admin endpoint does
    await g.check("z")


@pytest.mark.asyncio
async def test_a_changed_limit_applies_after_invalidate_not_before(session_factory):
    await add_user(session_factory, "c", limit=1.0)
    t = CostTracker()
    g = UsageGuard(t, session_factory, ttl_seconds=3600)
    spend(t, "c", 1.5)
    with pytest.raises(UsageLimitExceeded):
        await g.check("c")
    async with session_factory() as s:
        (await s.get(UserModel, "c")).usage_limit_usd = 5.0
        await s.commit()
    with pytest.raises(UsageLimitExceeded):                   # still cached
        await g.check("c")
    g.invalidate("c")
    await g.check("c")


@pytest.mark.asyncio
async def test_without_a_tracker_nothing_is_limited(session_factory):
    await add_user(session_factory, "n", limit=0.0)
    g = UsageGuard(None, session_factory)
    await g.check("n")
    assert (await g.status("n"))["tracked"] is False


@pytest.mark.asyncio
async def test_router_refuses_the_users_call_but_not_system_work(session_factory):
    await add_user(session_factory, "r", limit=1.0)
    t = CostTracker()
    spend(t, "r", 2.0)
    router = NS(usage_guard=UsageGuard(t, session_factory))
    enforce = lambda: LLMRouter._reserve_usage(router)       # noqa: E731
    await enforce()                                                # no user in context: system work, allowed
    token = current_user.set("r")
    try:
        with pytest.raises(UsageLimitExceeded):
            await enforce()
    finally:
        current_user.reset(token)
    token = current_user.set("someone-else")
    try:
        await add_user(session_factory, "someone-else")
        await enforce()                                            # another account is fine
    finally:
        current_user.reset(token)
    assert await LLMRouter._reserve_usage(NS(usage_guard=None)) == (None, 0.0)      # no guard configured: no limits


@pytest.mark.asyncio
async def test_concurrent_calls_cannot_all_pass_the_same_precheck(session_factory):
    """10 simultaneous 0.20 USD calls against a 0.50 USD limit: the reserve keeps total spend bounded."""
    import asyncio
    await add_user(session_factory, "burst", limit=0.5)
    t = CostTracker()
    g = UsageGuard(t, session_factory, reserve_usd=0.20)
    ok = refused = 0

    async def call():
        nonlocal ok, refused
        try:
            held = await g.reserve("burst")
        except UsageLimitExceeded:
            refused += 1
            return
        try:
            await asyncio.sleep(0.01)                       # the provider call
            spend(t, "burst", 0.20)
            ok += 1
        finally:
            g.release("burst", held)

    await asyncio.gather(*[call() for _ in range(10)])
    total = t.user_usage("burst")["cost_usd"]
    assert total <= 0.5 + 0.20 + 1e-9 and ok < 10 and refused >= 1
    assert g._pending == {}                                  # every reserve was released


@pytest.mark.asyncio
async def test_reserve_is_released_on_failure_and_unlimited_users_hold_nothing(session_factory):
    await add_user(session_factory, "f", limit=1.0)
    await add_user(session_factory, "free")
    g = UsageGuard(CostTracker(), session_factory, reserve_usd=0.3)
    assert await g.reserve("free") == 0.0
    held = await g.reserve("f")
    assert g._pending["f"] == 0.3
    g.release("f", held)                                     # the call failed: nothing recorded
    assert g._pending == {}
