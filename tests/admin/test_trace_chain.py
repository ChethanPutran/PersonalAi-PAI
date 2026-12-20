"""The traces linked to one request (pai.observability.chain) and GET /system/traces/{id}/chain."""

import asyncio

import pytest

from pai.observability.chain import (
    FOLLOW_UP_SPAN,
    MAX_FOLLOW_UP_SCAN,
    MAX_LINKED_TRACES,
    ChainRelation,
    FollowUpKind,
    build_chain,
    record_follow_up,
)
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, lifecycle_trace_id, set_tracer

RUN_ID = "run-7f3a"


async def _agent_run(tracer: Tracer, run_id: str, steps: int, *, resumed: bool = False) -> list[str]:
    """The spans the agent runtime writes: one agent.run trace, an agent.tool_call per step, and inside each the
    orchestrator's own execute_action trace under the call id (as pai.agent.loop + orchestrator.execute_action do)."""
    trace_id = lifecycle_trace_id("agent", run_id) + ("_resumed_1700000000" if resumed else "")
    call_ids = []
    with tracer.start_trace("agent.run", trace_id=trace_id, attributes={"user_id": "u1", "agent_id": run_id}):
        for step in range(1, steps + 1):
            call_id = f"{run_id}:{step}:{step:08x}"
            call_ids.append(call_id)
            async with tracer.span("agent.tool_call", agent_id=run_id, step=step, tool="web.search", call_id=call_id):
                with tracer.start_trace(
                    "orchestrator.execute_action", trace_id=call_id, attributes={"capability": "web.search"}
                ):
                    async with tracer.span(
                        "executor.builtin.execute_task", capability="web.search", parameters={"q": "x"}
                    ) as sp:
                        sp.set_attribute("result", {"results": [step]})
    return call_ids


@pytest.fixture
def tracer():
    previous = get_tracer()
    t = Tracer(TraceStore(persist_dir=None))
    set_tracer(t)
    yield t
    set_tracer(previous)


def test_an_agent_run_links_each_tool_call_trace_with_its_events(tracer):
    call_ids = asyncio.run(_agent_run(tracer, RUN_ID, 2))
    chain = build_chain(tracer.store, lifecycle_trace_id("agent", RUN_ID))
    assert [link.trace_id for link in chain.linked] == call_ids
    first = chain.linked[0]
    assert first.relation is ChainRelation.AGENT_TOOL_CALL and first.label == "agent step 1 · web.search"
    assert first.summary["name"] == "orchestrator.execute_action"
    assert any(e["name"] == "executor.builtin.execute_task" for e in first.events)
    assert chain.truncated is False


def test_a_tool_call_trace_links_back_to_its_agent_run(tracer):
    call_ids = asyncio.run(_agent_run(tracer, RUN_ID, 2))
    chain = build_chain(tracer.store, call_ids[1])
    assert [(link.trace_id, link.relation) for link in chain.linked] == [
        (lifecycle_trace_id("agent", RUN_ID), ChainRelation.PARENT_AGENT_RUN)
    ]
    # the parent is listed, but its other tool calls are not pulled in (the page only lists a parent)
    assert all(link.trace_id != call_ids[0] for link in chain.linked)


def test_a_request_that_started_an_agent_links_the_run_and_its_resumed_run_and_their_calls(tracer):
    async def go():
        with tracer.start_trace("orchestrator.run", trace_id="req1", attributes={"user_id": "u1", "goal": "research"}):
            async with tracer.span("task_runner.run:agent.start", task_id="t1", capability="agent.start"):
                async with tracer.span("executor.builtin.execute_task", capability="agent.start") as sp:
                    sp.set_attribute("result", {"agent_id": RUN_ID, "status": "running"})
        await _agent_run(tracer, RUN_ID, 1)
        await _agent_run(tracer, RUN_ID, 1, resumed=True)

    asyncio.run(go())
    chain = build_chain(tracer.store, "req1")
    runs = [link for link in chain.linked if link.relation is ChainRelation.AGENT_RUN]
    assert [r.trace_id for r in runs] == [
        lifecycle_trace_id("agent", RUN_ID),
        lifecycle_trace_id("agent", RUN_ID) + "_resumed_1700000000",
    ]
    assert runs[1].label.endswith("(resumed)")
    calls = [link for link in chain.linked if link.relation is ChainRelation.AGENT_TOOL_CALL]
    # both runs made a call with the same call id (step 1): it is listed once, under the first run
    assert [c.parent_trace_id for c in calls] == [runs[0].trace_id]


def test_links_to_traces_the_store_no_longer_holds_are_skipped(tracer):
    asyncio.run(_agent_run(tracer, RUN_ID, 1))
    tracer.store._events.pop(f"{RUN_ID}:1:00000001")
    tracer.store._summaries.pop(f"{RUN_ID}:1:00000001")
    assert build_chain(tracer.store, lifecycle_trace_id("agent", RUN_ID)).linked == []


def test_a_trace_without_links_has_an_empty_chain(tracer):
    async def go():
        with tracer.start_trace("orchestrator.run", trace_id="plain", attributes={"user_id": "u1"}):
            async with tracer.span("orchestrator.route") as sp:
                sp.set_attribute("route", "chat")

    asyncio.run(go())
    assert build_chain(tracer.store, "plain").linked == []


def test_the_chain_is_bounded(tracer):
    asyncio.run(_agent_run(tracer, RUN_ID, MAX_LINKED_TRACES + 5))
    chain = build_chain(tracer.store, lifecycle_trace_id("agent", RUN_ID))
    assert len(chain.linked) == MAX_LINKED_TRACES and chain.truncated is True


def test_the_chain_route_is_admin_only_and_returns_the_linked_traces(harness, tracer):
    # The route reads the process-wide tracer at request time; install this test's own store (the `tracer` fixture)
    # instead of relying on whatever an earlier test in the same process left there (ISS-0353).
    call_ids = asyncio.run(_agent_run(tracer, "run-http", 1))
    agent_trace = lifecycle_trace_id("agent", "run-http")
    c = harness.client
    path = f"/api/v1/system/traces/{agent_trace}/chain"
    assert c.get(path).status_code == 401
    assert c.get(path, headers=harness.user["h"]).status_code == 403
    r = c.get(path, headers=harness.H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["trace_id"] == agent_trace and [link["trace_id"] for link in body["linked"]] == call_ids
    assert body["linked"][0]["relation"] == "agent_tool_call" and body["linked"][0]["events"]
    assert c.get("/api/v1/system/traces/nope/chain", headers=harness.H).status_code == 404


def test_the_demo_seed_records_a_request_and_a_linked_agent_tool_call(tracer):
    from admin_helpers import seed_overview_traces

    request_id, agent_trace, call_id = seed_overview_traces(tracer)
    names = {e.name for e in tracer.store.get_trace(request_id)}
    assert {"orchestrator.route", "decomposer.decompose", "orchestrator.replan", "memory.remember_interaction"} <= names
    assert [link.trace_id for link in build_chain(tracer.store, agent_trace).linked] == [call_id]
    assert [(link.trace_id, link.relation) for link in build_chain(tracer.store, request_id).linked] == [
        (f"{request_id}-again", ChainRelation.FOLLOWED_UP_BY)
    ]


def _request(tracer: Tracer, trace_id: str, follow_up: tuple[FollowUpKind, str] | None = None) -> None:
    """One orchestrator.run trace; with `follow_up`, it records that it continues an earlier request (as the
    orchestrator does for an answer, a correction, a "try again" or a resume)."""
    with tracer.start_trace("orchestrator.run", trace_id=trace_id, attributes={"user_id": "u1"}):
        if follow_up is not None:
            record_follow_up(follow_up[0], follow_up[1], plan_id="plan-1")
        with tracer.span("orchestrator.route") as sp:
            sp.set_attribute("route", "act")


def test_an_answer_links_back_to_the_request_that_asked_and_the_request_lists_its_answer(tracer):
    _request(tracer, "asked")
    _request(tracer, "unrelated")
    _request(tracer, "answer", (FollowUpKind.ANSWER, "asked"))
    later = build_chain(tracer.store, "answer").linked
    assert [(link.trace_id, link.relation, link.follow_up) for link in later] == [
        ("asked", ChainRelation.FOLLOWS_UP, FollowUpKind.ANSWER)
    ]
    assert later[0].label.startswith("request whose question this answers")
    earlier = build_chain(tracer.store, "asked").linked
    assert [(link.trace_id, link.relation, link.follow_up) for link in earlier] == [
        ("answer", ChainRelation.FOLLOWED_UP_BY, FollowUpKind.ANSWER)
    ]
    assert earlier[0].label.startswith("answer to its question")
    # only ids were written: the span holds the kind, the earlier request id and the plan id
    span = next(e for e in tracer.store.get_trace("answer") if e.name == FOLLOW_UP_SPAN and e.kind == "span.end")
    assert span.attributes == {"follow_up": "answer", "earlier_request_id": "asked", "plan_id": "plan-1"}


def test_a_failed_request_lists_its_correction_its_try_again_and_its_resume_and_follow_ups_are_not_expanded(tracer):
    _request(tracer, "failed")
    _request(tracer, "fix", (FollowUpKind.CORRECTION, "failed"))
    _request(tracer, "again", (FollowUpKind.RETRY, "failed"))
    _request(tracer, "resumed", (FollowUpKind.RESUME, "again"))
    chain = build_chain(tracer.store, "failed")
    assert [(link.trace_id, link.follow_up) for link in chain.linked] == [
        ("fix", FollowUpKind.CORRECTION),
        ("again", FollowUpKind.RETRY),
    ]  # "resumed" continues "again", not "failed": one level only
    middle = build_chain(tracer.store, "again").linked
    assert [(link.trace_id, link.relation) for link in middle] == [
        ("failed", ChainRelation.FOLLOWS_UP),
        ("resumed", ChainRelation.FOLLOWED_UP_BY),
    ]


def test_a_follow_up_whose_earlier_trace_is_gone_or_malformed_links_nothing(tracer):
    _request(tracer, "orphan", (FollowUpKind.RETRY, "no-such-trace"))
    with tracer.start_trace("orchestrator.run", trace_id="odd", attributes={}):
        with tracer.span(FOLLOW_UP_SPAN, follow_up="teleport", earlier_request_id="orphan"):
            pass
        with tracer.span(FOLLOW_UP_SPAN, follow_up="answer", earlier_request_id=""):
            pass
    record_follow_up(FollowUpKind.ANSWER, None)  # no id: nothing written (and no active trace here either)
    assert build_chain(tracer.store, "orphan").linked == []
    assert build_chain(tracer.store, "odd").linked == []


def test_the_search_for_later_follow_ups_is_bounded(tracer):
    _request(tracer, "first")
    for i in range(MAX_FOLLOW_UP_SCAN):
        _request(tracer, f"filler-{i:04d}")
    _request(tracer, "too-late", (FollowUpKind.ANSWER, "first"))
    # the follow-up started after MAX_FOLLOW_UP_SCAN other traces: not found from the earlier side ...
    assert build_chain(tracer.store, "first").linked == []
    # ... but the later request still links back
    assert [link.trace_id for link in build_chain(tracer.store, "too-late").linked] == ["first"]
