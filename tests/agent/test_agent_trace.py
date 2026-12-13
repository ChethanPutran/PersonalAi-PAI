"""An agent run is traced: one trace per run, a span per model call and per tool call (with the id of the action's own trace)."""

import pytest
from agent_fakes import FakeSource, ScriptedLLM, act, fin, finished, make_runtime

from pai.agent.models import AgentSpec
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture
def store():
    before, s = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(s))
    yield s
    set_tracer(before)


def _events(store, trace_id):
    return store.get_trace(trace_id)


async def test_a_run_has_its_own_trace_with_model_and_tool_call_spans(store):
    rt = make_runtime(ScriptedLLM(act("browser.read"), fin("all done")), FakeSource())
    info = await rt.spawn("alice", AgentSpec(goal="read a page", tools=["browser.*"]))
    run = await finished(rt, "alice", info.id)
    tid = f"agent_{info.id}"
    ev = _events(store, tid)
    assert ev, "no trace was written for the agent run"
    start = next(e for e in ev if e.kind == "trace.start")
    assert (
        start.name == "agent.run" and start.attributes["agent_id"] == info.id and start.attributes["user_id"] == "alice"
    )
    ends = [e for e in ev if e.kind == "span.end"]
    assert sorted(e.name for e in ends).count("agent.model_call") == 2  # the action, then the finish
    (tool,) = [e for e in ends if e.name == "agent.tool_call"]
    assert tool.attributes["tool"] == "browser.read" and tool.attributes["call_id"].startswith(f"{info.id}:1:")
    assert store.get_summary(tid).status == "completed" and run.state.value == "completed"


async def test_a_failed_run_makes_the_trace_failed(store):
    rt = make_runtime(ScriptedLLM("this is not json", "still not json", "nope", "never"), FakeSource())
    info = await rt.spawn("alice", AgentSpec(goal="x", tools=["browser.*"]))
    await finished(rt, "alice", info.id)
    assert store.get_summary(f"agent_{info.id}").status == "failed"
