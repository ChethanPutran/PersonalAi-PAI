"""Per-account usage: each call is attributed to the user who caused it and counted per calendar month (UTC)."""
import json
from datetime import datetime, timezone

from pai.llm.cost import CostTracker, current_user, month_bounds, month_key


def ts(y, m, d, h=12):
    return datetime(y, m, d, h, tzinfo=timezone.utc).timestamp()


def rec(t, user=None, cost=0.5, tokens=100, **kw):
    t.record(provider="p", model="m", prompt_tokens=tokens, completion_tokens=0, total_tokens=tokens,
             cost_usd=cost, cost_source="configured", user_id=user, ts=kw.get("ts"))


def test_month_helpers():
    assert month_key(ts(2026, 12, 31, 23)) == "2026-12" and month_key(ts(2027, 1, 1, 0)) == "2027-01"
    start, end = month_bounds(ts(2026, 12, 15))
    assert (start, end) == (ts(2026, 12, 1, 0), ts(2027, 1, 1, 0))
    assert month_bounds(ts(2026, 2, 10))[1] == ts(2026, 3, 1, 0)


def test_usage_is_per_user_and_only_this_month():
    t = CostTracker()
    rec(t, "alice", 0.5, ts=ts(2026, 12, 2))
    rec(t, "alice", 0.25, ts=ts(2026, 12, 20))
    rec(t, "alice", 9.0, ts=ts(2026, 11, 30))            # last month: not counted
    rec(t, "bob", 1.0, ts=ts(2026, 12, 3))
    rec(t, None, 7.0, ts=ts(2026, 12, 4))                # system work: global only
    now = ts(2026, 12, 25)
    a, b = t.user_usage("alice", now=now), t.user_usage("bob", now=now)
    assert a["cost_usd"] == 0.75 and a["calls"] == 2 and a["tokens"] == 200
    assert b["cost_usd"] == 1.0
    assert t.user_usage("nobody", now=now)["cost_usd"] == 0
    assert t.user_usage("alice", now=ts(2027, 1, 2))["cost_usd"] == 0          # a new month starts at zero
    assert set(t.users_usage(now=now)) == {"alice", "bob"}
    assert t.total_cost_usd == 0.5 + 0.25 + 9.0 + 1.0 + 7.0                    # the global total still counts everything


def test_unpriced_calls_count_tokens_but_not_cost():
    t = CostTracker()
    rec(t, "alice", None, tokens=50, ts=ts(2026, 12, 2))
    u = t.user_usage("alice", now=ts(2026, 12, 3))
    assert u["cost_usd"] == 0 and u["tokens"] == 50 and u["unpriced_calls"] == 1


def test_the_user_comes_from_the_context_variable():
    t = CostTracker()
    token = current_user.set("carol")
    try:
        rec(t, None, 0.1, ts=ts(2026, 12, 2))
    finally:
        current_user.reset(token)
    rec(t, None, 0.2, ts=ts(2026, 12, 2))
    assert t.user_usage("carol", now=ts(2026, 12, 3))["cost_usd"] == 0.1
    assert list(t.users_usage(now=ts(2026, 12, 3))) == ["carol"]


def test_per_user_usage_survives_a_restart_through_the_ledger(tmp_path):
    path = tmp_path / "usage.jsonl"
    t1 = CostTracker(ledger_path=path)
    rec(t1, "alice", 0.5, ts=ts(2026, 12, 2))
    rec(t1, None, 0.5, ts=ts(2026, 12, 2))
    t2 = CostTracker(ledger_path=path)                   # restart
    assert t2.user_usage("alice", now=ts(2026, 12, 3))["cost_usd"] == 0.5
    assert t2.total_cost_usd == 1.0


def test_an_old_ledger_without_user_ids_still_loads(tmp_path):
    path = tmp_path / "usage.jsonl"
    old = {"ts": ts(2026, 12, 2), "provider": "p", "model": "m", "route": "chat", "prompt_tokens": 1,
           "completion_tokens": 1, "total_tokens": 2, "cost_usd": 0.1, "cost_source": "configured"}
    path.write_text(json.dumps(old) + "\n")
    t = CostTracker(ledger_path=path)
    assert t.total_cost_usd == 0.1 and t.users_usage(now=ts(2026, 12, 3)) == {}


import pytest  # noqa: E402

from pai.orchestration.orchestrator import TaskOrchestrator  # noqa: E402


@pytest.mark.asyncio
async def test_orchestrator_run_attributes_to_the_user_and_resets():
    seen = []

    class Fake:
        async def _run(self, **kw):
            seen.append((current_user.get(), kw["goal"]))
            return {"status": "completed"}

    out = await TaskOrchestrator.run(Fake(), user_id="u1", goal="hi", session_id="s")
    assert out == {"status": "completed"} and seen == [("u1", "hi")]
    assert current_user.get() is None                       # nothing leaks into the next, unrelated, call


@pytest.mark.asyncio
async def test_attribution_is_reset_even_when_the_run_fails():
    emitted = []

    class Boom:
        async def _run(self, **kw):
            raise RuntimeError("x")

        def _emit(self, event_type, payload):
            emitted.append(payload.get("stage"))

    with pytest.raises(RuntimeError):
        await TaskOrchestrator.run(Boom(), user_id="u1", goal="hi")
    assert current_user.get() is None
    assert emitted == ["failed"]                            # a failed run tells the status stream
