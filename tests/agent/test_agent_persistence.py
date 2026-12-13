"""Agents survive a server restart: finished ones stay readable, running ones come back paused and can resume."""

from datetime import UTC

import pytest
from agent_fakes import FakeSource, ScriptedLLM, act, fin, finished, make_runtime, until

from pai.agent.errors import AgentNotFound
from pai.agent.models import AgentSpec, AgentState
from pai.agent.store import MemoryAgentStore

SPEC = AgentSpec(goal="find a playlist", tools=["browser.*"])


@pytest.mark.asyncio
async def test_a_finished_agent_is_saved_and_readable_after_a_restart():
    store = MemoryAgentStore()
    rt = make_runtime(ScriptedLLM(act("browser.read"), fin("Found it")), store=store)
    await rt.initialize()
    info = await rt.spawn("alice", SPEC)
    await finished(rt, "alice", info.id)
    assert store.rows[info.id]["state"] == "completed" and store.rows[info.id]["result"] == "Found it"

    rt2 = make_runtime(ScriptedLLM(), store=store)  # "the server restarted"
    await rt2.initialize()
    again = rt2.info("alice", info.id)
    assert again.state is AgentState.COMPLETED and again.result == "Found it" and again.steps == 2
    assert [e.seq for e in rt2.events("alice", info.id)] == [e.seq for e in rt.events("alice", info.id)]
    with pytest.raises(AgentNotFound):
        rt2.info("bob", info.id)  # still the owner's only


@pytest.mark.asyncio
async def test_a_running_agent_comes_back_paused_and_resumes_where_it_was():
    store = MemoryAgentStore()

    async def block_then_stop(messages):  # the 2nd model call never answers: the "crash"
        raise RuntimeError("server went away")

    rt = make_runtime(ScriptedLLM(act("browser.read"), block_then_stop, block_then_stop, block_then_stop), store=store)
    await rt.initialize()
    info = await rt.spawn("alice", SPEC)
    await until(lambda: store.rows.get(info.id, {}).get("steps", 0) >= 2)
    # simulate the restart: the saved row says "running" but nothing is running any more
    store.rows[info.id]["state"] = "running"

    llm2 = ScriptedLLM(fin("Resumed and done"))
    rt2 = make_runtime(llm2, store=store)
    await rt2.initialize()
    back = rt2.info("alice", info.id)
    assert back.state is AgentState.PAUSED and back.pause_reason == "server_restart"
    assert back.tools == ["browser.open", "browser.read"]

    await rt2.resume("alice", info.id)
    run = await finished(rt2, "alice", info.id)
    assert run.state is AgentState.COMPLETED and run.result == "Resumed and done"
    # the model was shown what it had already done, and told it was stopped
    seen = "\n".join(m.content for m in llm2.calls[0])
    assert "browser.read" in seen and "you were stopped" in seen
    assert run.steps >= 3  # it kept counting, it did not start over


@pytest.mark.asyncio
async def test_cancelling_a_restored_agent_works_without_a_running_loop():
    store = MemoryAgentStore()
    rt = make_runtime(
        ScriptedLLM(act("browser.read"), RuntimeError("x"), RuntimeError("x"), RuntimeError("x")), store=store
    )
    await rt.initialize()
    info = await rt.spawn("alice", SPEC)
    await until(lambda: store.rows.get(info.id, {}).get("steps", 0) >= 2)
    store.rows[info.id]["state"] = "running"

    rt2 = make_runtime(ScriptedLLM(), store=store)
    await rt2.initialize()
    out = await rt2.cancel("alice", info.id)
    assert out.state is AgentState.CANCELLED


@pytest.mark.asyncio
async def test_the_sql_store_round_trips_a_run(session_factory):
    from pai.agent.models import AgentEvent, AgentEventKind
    from pai.agent.store import SqlAgentStore

    store = SqlAgentStore(session_factory)
    ev = AgentEvent(
        seq=1,
        ts=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
        kind=AgentEventKind.THOUGHT,
        data={"text": "hi"},
    )
    rec = {
        "id": "agt_1",
        "user_id": "u1",
        "session_id": "s",
        "name": "n",
        "state": "running",
        "spec": SPEC.model_dump(mode="json"),
        "tools": ["browser.read"],
        "steps": 2,
        "result": None,
        "error": None,
        "pause_reason": None,
        "events": [ev.wire()],
        "last_seq": 1,
        "created_at": ev.ts.isoformat(),
        "started_at": None,
        "finished_at": None,
    }
    await store.save(rec)
    rec["state"], rec["steps"] = "completed", 3
    await store.save(rec)  # an update, not a second row
    rows = await store.load_all()
    assert len(rows) == 1 and rows[0]["state"] == "completed" and rows[0]["steps"] == 3
    assert AgentEvent.from_wire(rows[0]["events"][0]).data == {"text": "hi"}
    await store.delete("agt_1")
    assert await store.load_all() == []


def _rec(agent_id, state, finished_days_ago, spec=SPEC):
    from datetime import datetime, timedelta

    when = datetime.now(UTC) - timedelta(days=finished_days_ago)
    return {
        "id": agent_id,
        "user_id": "u1",
        "session_id": "s",
        "name": "n",
        "state": state,
        "spec": spec.model_dump(mode="json"),
        "tools": [],
        "steps": 1,
        "result": None,
        "error": None,
        "pause_reason": None,
        "events": [],
        "last_seq": 0,
        "created_at": when.isoformat(),
        "started_at": None,
        "finished_at": when.isoformat() if state in ("completed", "failed", "cancelled") else None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["memory", "sql"])
async def test_old_finished_runs_are_deleted_and_live_ones_are_not(kind, session_factory):
    from datetime import datetime, timedelta

    from pai.agent.store import SqlAgentStore

    store = MemoryAgentStore() if kind == "memory" else SqlAgentStore(session_factory)
    for rec in (
        _rec("old_done", "completed", 40),
        _rec("old_failed", "failed", 31),
        _rec("new_done", "completed", 2),
        _rec("old_but_running", "running", 90),
        _rec("old_paused", "paused", 90),
    ):
        await store.save(rec)
    gone = await store.delete_finished_before(datetime.now(UTC) - timedelta(days=30))
    assert gone == 2
    assert {r["id"] for r in await store.load_all()} == {"new_done", "old_but_running", "old_paused"}


@pytest.mark.asyncio
async def test_the_runtime_prunes_at_start_and_not_when_retention_is_zero():
    from pai.agent.runtime import RuntimeLimits

    store = MemoryAgentStore()
    await store.save(_rec("old_done", "completed", 40))
    await store.save(_rec("new_done", "completed", 1))
    rt = make_runtime(ScriptedLLM(), store=store)
    await rt.initialize()
    assert set(store.rows) == {"new_done"}
    keep = MemoryAgentStore()
    await keep.save(_rec("old_done", "completed", 400))
    rt2 = make_runtime(ScriptedLLM(), store=keep, limits=RuntimeLimits(saved_retention_days=0))
    await rt2.initialize()
    assert set(keep.rows) == {"old_done"}


class RecordingNotifier:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def notify(self, user_id, title, body, data):
        if self.fail:
            raise RuntimeError("push down")
        self.sent.append((user_id, title, body, data))


@pytest.mark.asyncio
async def test_the_user_is_pushed_when_an_agent_finishes():
    note = RecordingNotifier()
    rt = make_runtime(ScriptedLLM(act("browser.read"), fin("Found it\n  on page 2")), notifier=note)
    await rt.initialize()
    info = await rt.spawn("alice", SPEC)
    await finished(rt, "alice", info.id)
    ((user, title, body, data),) = note.sent
    assert user == "alice" and title.startswith("✅") and body == "Found it on page 2"
    assert data == {"type": "agent", "agent_id": info.id, "event": "final"}


@pytest.mark.asyncio
async def test_a_failing_push_does_not_touch_the_run():
    rt = make_runtime(ScriptedLLM(fin("ok")), notifier=RecordingNotifier(fail=True))
    await rt.initialize()
    info = await rt.spawn("alice", SPEC)
    run = await finished(rt, "alice", info.id)
    assert run.state is AgentState.COMPLETED


@pytest.mark.asyncio
async def test_a_crash_pushes_a_stop_and_a_user_cancel_pushes_nothing():
    note = RecordingNotifier()
    rt = make_runtime(ScriptedLLM(), notifier=note)  # no scripted reply: the model call fails
    await rt.initialize()
    info = await rt.spawn("alice", SPEC)
    await finished(rt, "alice", info.id)
    assert [t for _, t, _, _ in note.sent] == [f"⚠️ {rt.info('alice', info.id).name} stopped"]
    note2 = RecordingNotifier()
    rt2 = make_runtime(ScriptedLLM(act("browser.read"), act("browser.read"), fin("x")), notifier=note2)
    await rt2.initialize()
    info2 = await rt2.spawn("alice", SPEC)
    await rt2.cancel("alice", info2.id)
    assert note2.sent == []


@pytest.mark.asyncio
async def test_a_question_to_the_user_is_pushed():
    from agent_fakes import until

    note = RecordingNotifier()
    rt = make_runtime(ScriptedLLM(act("ask_user", question="Which   playlist?")), notifier=note)
    await rt.initialize()
    info = await rt.spawn("alice", SPEC)
    await until(lambda: rt.get("alice", info.id).state is AgentState.WAITING_USER)
    ((_user, title, body, data),) = note.sent
    assert title.startswith("❓") and body == "Which playlist?" and data["event"] == "question"
    await rt.cancel("alice", info.id)


@pytest.mark.asyncio
async def test_a_call_cut_off_by_the_restart_is_flagged_not_replayed():
    store = MemoryAgentStore()

    async def down(messages):
        raise RuntimeError("server went away")

    rt = make_runtime(ScriptedLLM(act("browser.read"), down, down, down), store=store)
    await rt.initialize()
    info = await rt.spawn("alice", SPEC)
    await until(lambda: store.rows.get(info.id, {}).get("steps", 0) >= 2)
    row = store.rows[info.id]
    row["state"] = "running"
    row["events"] = [e for e in row["events"] if e.get("kind") != "observation"]  # the result was never saved
    assert any(e.get("kind") == "action" for e in row["events"])

    source = FakeSource()
    llm2 = ScriptedLLM(fin("checked"))
    rt2 = make_runtime(llm2, source=source, store=store)
    await rt2.initialize()
    await rt2.resume("alice", info.id)
    await finished(rt2, "alice", info.id)
    seen = "\n".join(m.content for m in llm2.calls[0])
    assert "interrupted before its result was recorded" in seen and "may or may not have taken effect" in seen
    assert source.calls == []  # nothing was run again by the server
