"""Step 4: the admin endpoints, the owner's /why, and the bounded views (functions called directly, real tracer + store)."""

import asyncio

import pytest
from fastapi import HTTPException

from pai.api.routes import observability as obs
from pai.causal.view import MAX_NODES, graph_view
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer
from pai.orchestration import slash_commands as sc
from pai.orchestration.builtins.assist import build_assist_capabilities


@pytest.fixture
def store():
    previous = get_tracer()
    st = TraceStore(persist_dir=None)
    set_tracer(Tracer(st))
    yield st
    set_tracer(previous)


def record(trace_id, user, goal, *, fail=True):
    async def go():
        with get_tracer().start_trace("chat", trace_id=trace_id, attributes={"user_id": user, "goal": goal}):
            async with get_tracer().span(
                "dag.execute", tasks=[{"id": "t1", "capability": "files.write", "depends_on": []}]
            ):
                async with get_tracer().span("dag.task:files.write", task_id="t1", capability="files.write") as sp:
                    if fail:
                        sp.set_error("Device d did not respond in 30s")

    asyncio.run(go())


def test_the_endpoints_return_the_graph_and_the_diagnosis(store):
    record("tr1", "u1", "save the file")
    graph = asyncio.run(obs.get_trace_graph("tr1"))
    assert graph["trace_id"] == "tr1" and any(n["id"] == "task:t1" for n in graph["nodes"]) and graph["failures"]
    d = asyncio.run(obs.diagnose_trace("tr1", None))
    assert d["root_cause"]["code"] == "device_timeout" and d["confidence"] == "high"
    for fn in (obs.get_trace_graph,):
        with pytest.raises(HTTPException) as e:
            asyncio.run(fn("nope"))
        assert e.value.status_code == 404


def test_the_graph_view_is_bounded_and_keeps_the_failure_and_its_causes():
    from pai.causal.graph import CausalGraph
    from pai.causal.models import CausalNode, NodeKind, NodeStatus

    g = CausalGraph("big")
    for i in range(MAX_NODES + 50):
        g.add_node(
            CausalNode(
                id=f"op{i}", kind=NodeKind.OPERATION, name="x", started_at=float(i), attributes={"big": "y" * 5000}
            )
        )
    g.add_node(
        CausalNode(
            id="task:z",
            kind=NodeKind.TASK,
            name="dag.task:a.b",
            status=NodeStatus.FAILED,
            started_at=9999.0,
            error="e" * 1000,
        )
    )
    v = graph_view(g)
    assert len(v["nodes"]) == MAX_NODES and v["truncated"] and v["total_nodes"] == MAX_NODES + 51
    assert "task:z" in {n["id"] for n in v["nodes"]} and v["failures"] == ["task:z"]
    node = next(n for n in v["nodes"] if n["id"] == "task:z")
    assert len(node["error"]) < 400
    assert "_keys" in next(n for n in v["nodes"] if n["id"] == "op0")["attributes"]


def _caps():
    built = build_assist_capabilities(
        plugin_manager=None,
        capability_router=None,
        device_manager=None,
        memory_manager=None,
        session_factory=None,
        get_cost_tracker=lambda: None,
    )
    return {c.id: c for c in built}["request.diagnose"]


def test_why_explains_the_callers_latest_failure_only(store):
    record("tr_mine_ok", "u1", "fine", fail=False)
    record("tr_mine", "u1", "save the file")
    record("tr_other", "u2", "someone else's request")
    cap = _caps()
    out = asyncio.run(cap.handler({}, user_id="u1"))
    assert out["trace_id"] == "tr_mine" and out["cause"]["code"] == "device_timeout" and out["confidence"] == "high"
    text = sc.format_why(out)
    assert "did not respond" in text or "too long" in text
    assert "someone else" not in text
    # someone else's request, by id, is a plain "not found"; and the caller sees nothing of u2 without naming it
    with pytest.raises(ValueError, match="can't find"):
        asyncio.run(cap.handler({"trace_id": "tr_other"}, user_id="u1"))
    assert asyncio.run(cap.handler({"trace_id": "tr_other"}, user_id="u2"))["goal"].startswith("someone")
    assert asyncio.run(cap.handler({}, user_id="nobody")) == {"found": False}
    assert "don't see" in sc.format_why({"found": False})


def test_why_says_when_the_record_does_not_explain_it(store):
    out = {
        "found": True,
        "trace_id": "t",
        "goal": "g",
        "unknown": True,
        "cause": None,
        "evidence": ["task:t1 failed with: odd"],
    }
    text = sc.format_why(out)
    assert "can't tell" in text and "odd" in text


def test_the_slash_command_is_registered_and_allowed():
    assert sc.parse("/why").command.capability == "request.diagnose"
    assert sc.parse("/why abc123").command.build_params("abc123") == {"trace_id": "abc123"}
    assert "request.diagnose" in sc.ALLOWED


def test_the_replay_endpoint_verifies_a_router_cause_and_rejects_bad_probes(store):
    decision = {
        "preferred_device_id": None,
        "candidates": [],
        "rejected": [{"device": "phone", "plugin": "camera", "reason": "permission not allowed on the device: camera"}],
    }

    async def go():
        with get_tracer().start_trace("chat", trace_id="trr", attributes={"user_id": "u1", "goal": "photo"}):
            async with get_tracer().span(
                "dag.execute", tasks=[{"id": "t1", "capability": "notes.add", "depends_on": []}]
            ):
                async with get_tracer().span("dag.task:notes.add", task_id="t1", capability="notes.add") as sp:
                    async with get_tracer().span("router.resolve", capability="notes.add") as r:
                        r.set_attribute("candidate_count", 0)
                        r.set_attribute("decision", decision)
                    sp.set_error("no target")

    asyncio.run(go())
    out = asyncio.run(obs.replay_trace("trr", ["device_online:phone"]))
    assert out["diagnosis"]["root_cause"]["code"] == "permission_needed"
    assert out["replay"]["verification"]["verified"] is True
    assert out["replay"]["counterfactuals"][0]["flipped"] is False  # an unrelated probe changes nothing
    with pytest.raises(HTTPException) as e:
        asyncio.run(obs.replay_trace("trr", ["nonsense"]))
    assert e.value.status_code == 422


def test_diagnose_carries_proposals_and_why_records_them_for_the_outcomes_endpoint(store):
    from pai.causal import LEDGER

    decision = {
        "preferred_device_id": None,
        "candidates": [],
        "rejected": [{"device": "phone", "plugin": "camera", "reason": "permission not allowed on the device: camera"}],
    }

    async def go():
        with get_tracer().start_trace("chat", trace_id="trp", attributes={"user_id": "u9", "goal": "photo"}):
            async with get_tracer().span(
                "dag.execute", tasks=[{"id": "t1", "capability": "notes.add", "depends_on": []}]
            ):
                async with get_tracer().span("dag.task:notes.add", task_id="t1", capability="notes.add") as sp:
                    async with get_tracer().span("router.resolve", capability="notes.add") as r:
                        r.set_attribute("candidate_count", 0)
                        r.set_attribute("decision", decision)
                    sp.set_error("no target")

    asyncio.run(go())
    d = asyncio.run(obs.diagnose_trace("trp", None))
    assert d["proposals"] and d["proposals"][0]["auto_executable"] is False
    out = asyncio.run(_caps().handler({}, user_id="u9"))
    assert out["proposals"][0]["title"].startswith("Allow the permission")
    seen = asyncio.run(obs.proposal_outcomes("u9", 50))
    assert [p["trace_id"] for p in seen["proposals"]] == ["trp"] and seen["outcomes"][0]["status"] == "no later runs"
    assert asyncio.run(obs.proposal_outcomes("someone-else", 50)) == {"proposals": [], "outcomes": []}
    LEDGER._records.clear()
