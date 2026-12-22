"""The engine on a non-PAI trace: spans named after DEFAULT_SCHEMA (a small build pipeline), recorded with pai-trace."""

from __future__ import annotations

import asyncio
import json
import re

import pytest

from pai_causal import (
    DEFAULT_SCHEMA,
    BuildContext,
    CausalEdge,
    CausalGraph,
    CausalNode,
    EdgeType,
    Evidence,
    Ledger,
    NodeKind,
    NodeStatus,
    Proposal,
    RuleSet,
    TraceSchema,
    analyze_traces,
    build_graph,
    build_graph_from_file,
    compare,
    diagnose,
    error_text_rule,
    graph_view,
    make_cause,
)
from pai_causal.analyzer import DEFAULT_RULES, VERIFIED_STRENGTH, failure_origins
from pai_trace.store import TraceStore
from pai_trace.tracer import Tracer, get_tracer, set_tracer

PLAN = [
    {"id": "fetch", "capability": "git.clone", "depends_on": []},
    {"id": "build", "capability": "make.build", "depends_on": ["fetch"]},
    {"id": "deploy", "capability": "k8s.apply", "depends_on": ["build"]},
]


@pytest.fixture
def store():
    previous = get_tracer()
    st = TraceStore(persist_dir=None)
    set_tracer(Tracer(st))
    yield st
    set_tracer(previous if previous is not None else Tracer())


def record(
    store: TraceStore,
    trace_id: str,
    *,
    build_error: str | None = "make: *** connection to cache timed out",
    runner: str = "runner-1",
    snapshot: dict | None = None,
    version: str = "1.0",
) -> CausalGraph:
    """A pipeline: clone, build (fails with `build_error`), deploy (never runs when build fails)."""

    async def go() -> None:
        tracer = get_tracer()
        with tracer.start_trace("pipeline.run", trace_id=trace_id, attributes={"repo": "demo"}):
            async with tracer.span("state.snapshot", snapshot=snapshot or {"runners": 2, "version": version}):
                pass
            async with tracer.span("plan", tasks=PLAN):
                async with tracer.span("task:git.clone", task_id="fetch", capability="git.clone", device_id=runner):
                    async with tracer.span("decision.runner", chosen=runner):
                        pass
                async with tracer.span(
                    "task:make.build",
                    task_id="build",
                    capability="make.build",
                    device_id=runner,
                    inputs=[{"from_task": "fetch"}],
                    runner_version=version,
                ) as sp:
                    if build_error:
                        sp.set_error(build_error)
                if not build_error:
                    async with tracer.span("task:k8s.apply", task_id="deploy", capability="k8s.apply"):
                        pass

    asyncio.run(go())
    return build_graph(store.get_trace(trace_id))


def test_the_default_schema_builds_tasks_plan_edges_decisions_state_and_lineage(store):
    g = record(store, "p1")
    kinds = {n.id: n.kind for n in g.nodes}
    assert kinds["task:fetch"] == kinds["task:build"] == kinds["task:deploy"] == NodeKind.TASK
    assert any(n.kind == NodeKind.DECISION and n.name == "decision.runner" for n in g.nodes)
    assert any(n.kind == NodeKind.STATE for n in g.nodes)
    deploy = g.node("task:deploy")
    assert deploy.status == NodeStatus.SKIPPED and "task:build" in deploy.error
    types = {(e.source, e.target): e.type for e in g.edges if e.type != EdgeType.TRIGGERED}
    assert types[("task:fetch", "task:build")] in (EdgeType.DEPENDS_ON, EdgeType.CONSUMED)
    assert any(e.type == EdgeType.CONSUMED and (e.source, e.target) == ("task:fetch", "task:build") for e in g.edges)
    assert g.schema is DEFAULT_SCHEMA
    assert all(e.evidence == Evidence.VERIFIED_DEPENDENCY for e in g.edges)


def test_a_failure_is_diagnosed_from_its_own_error_with_the_default_rules(store):
    g = record(store, "p2")
    d = diagnose(g)
    assert d.failure_id == "task:build" and d.root_cause is not None
    assert (d.root_cause.code, d.root_cause.strength, d.confidence) == ("device_timeout", VERIFIED_STRENGTH, "high")
    assert d.root_cause.path == ["task:build"] and "timed out" in d.evidence[0]
    # the skipped step is explained by what it waited for
    skipped = diagnose(g, "task:deploy")
    assert skipped.failure_id == "task:build" and skipped.summary.startswith("task:deploy was skipped")
    assert [n.id for n in failure_origins(g)] == ["task:build"]
    diagnose(g, annotate=True)  # the cause is the failure itself: no edge to itself
    assert not any(e.type == EdgeType.FAILED_BECAUSE for e in g.edges)


def test_an_unexplained_failure_is_unknown_and_a_success_has_nothing_to_explain(store):
    d = diagnose(record(store, "p3", build_error="exit status 2"))
    assert d.unknown and d.root_cause is None and d.confidence == "unknown" and "exit status 2" in d.evidence[0]
    ok = diagnose(record(store, "p4", build_error=None))
    assert ok.unknown and ok.summary == "Nothing failed in this request."


def test_application_rules_are_pluggable_and_ranked_upstream_first(store):
    g = record(store, "p5", build_error="exit status 2")

    def slow_clone(graph: CausalGraph, node: CausalNode) -> list:
        if node.id != "task:fetch":
            return []
        return [make_cause("stale_cache", node.id, "slow_clone", "circumstantial", ["clone used a stale mirror"])]

    def cache_rule(graph: CausalGraph, node: CausalNode) -> list:
        return [make_cause("cache_miss", node.id, "cache", VERIFIED_STRENGTH, ["no cache"], {"cache_miss": ("m", "h")})]

    rules = RuleSet(failure=(*DEFAULT_RULES.failure, cache_rule), upstream=(slow_clone,))
    d = diagnose(g, rules=rules)
    assert d.root_cause.code == "cache_miss" and d.root_cause.message == "m" and d.confidence == "high"
    assert [a.code for a in d.alternatives] == ["stale_cache"]  # circumstantial ranks below verified
    custom = error_text_rule([(re.compile("exit status"), "build_broken")], {"build_broken": ("Broken.", "Fix it.")})
    d2 = diagnose(g, rules=RuleSet(failure=(custom,)))
    assert d2.root_cause.code == "build_broken" and d2.summary == "Broken. Fix it."


def test_a_custom_schema_and_an_edge_hook_read_another_vocabulary():
    def link_jobs(graph: CausalGraph, ctx: BuildContext) -> None:
        by_job = {ctx.attributes(s).get("job"): ctx.node_of[s] for s in ctx.span_ids() if ctx.attributes(s).get("job")}
        if "a" in by_job and "b" in by_job:
            graph.add_edge(CausalEdge(by_job["a"], by_job["b"], EdgeType.LIFECYCLE))

    schema = TraceSchema(
        task_prefixes=("step/",),
        task_id_attribute="step",
        plan_span="workflow",
        replan_span=None,
        edge_hooks=(link_jobs,),
    )

    def ev(kind, span, name, parent=None, ts=0.0, **attrs):
        return {
            "trace_id": "c1",
            "span_id": span,
            "parent_span_id": parent,
            "kind": kind,
            "name": name,
            "timestamp": ts,
            "attributes": attrs,
        }

    events = [
        ev(
            "span.start",
            "w",
            "workflow",
            ts=1,
            tasks=[{"id": "s1", "capability": "x"}, {"id": "s2", "capability": "y"}],
        ),
        ev("span.start", "a", "enqueue", "w", 2, job="a"),
        ev("span.end", "a", "enqueue", "w", 3, job="a"),
        ev("span.start", "b", "run", "w", 4, job="b"),
        ev("span.end", "b", "run", "w", 5, job="b"),
        ev("span.start", "s1", "step/x", "w", 6, step="s1"),
        {**ev("span.end", "s1", "step/x", "w", 7, step="s1"), "error": "disk full"},
        ev(
            "span.end",
            "w",
            "workflow",
            None,
            8,
            tasks=[{"id": "s1", "capability": "x"}, {"id": "s2", "capability": "y"}],
        ),
    ]
    g = build_graph(events, schema)
    assert g.node("task:s1").kind == NodeKind.TASK and g.node("task:s2").name == "step/y"
    assert any(e.type == EdgeType.LIFECYCLE and (e.source, e.target) == ("a", "b") for e in g.edges)
    assert diagnose(g).root_cause.code == "no_space"


def test_a_replan_records_which_step_replaced_which():
    def ev(kind, span, name, ts, **attrs):
        return {
            "trace_id": "r",
            "span_id": span,
            "parent_span_id": None,
            "kind": kind,
            "name": name,
            "timestamp": ts,
            "attributes": attrs,
        }

    events = [
        ev("span.start", "t1", "task:a", 1, task_id="t1"),
        {**ev("span.end", "t1", "task:a", 2, task_id="t1"), "error": "bad input"},
        ev("span.start", "rp", "replan", 3, failed_steps=["t1"], replacement_steps=["r1_t1"]),
        ev("span.end", "rp", "replan", 4),
        ev("span.start", "r1", "task:a", 5, task_id="r1_t1"),
        ev("span.end", "r1", "task:a", 6, task_id="r1_t1"),
    ]
    g = build_graph(events)
    assert any(e.type == EdgeType.REPLACED_BY and (e.source, e.target) == ("task:t1", "task:r1_t1") for e in g.edges)
    assert g.node("task:t1").attributes["replaced_by"] == ["r1_t1"]


def test_a_trace_file_is_read_line_by_line_and_bad_lines_are_skipped(store, tmp_path):
    record(store, "p6")
    path = tmp_path / "p6.jsonl"
    lines = [json.dumps(e.to_dict()) for e in store.get_trace("p6")]
    path.write_text("\n".join([*lines[:2], "{cut off", *lines[2:]]) + "\n", encoding="utf-8")
    g = build_graph_from_file(path)
    assert g.trace_id == "p6" and diagnose(g).root_cause.code == "device_timeout"


def test_compare_patterns_ledger_and_view_work_on_the_default_schema(store):
    good = record(store, "g1", build_error=None, version="1.0")
    bad = record(store, "b1", version="1.1")
    changes = compare(good, bad)
    assert ("state", "version") in {(c.area, c.subject) for c in changes}
    assert any(c.area == "task" and c.subject.startswith("build") and c.after == "failed" for c in changes)

    graphs = [record(store, f"x{i}", runner="runner-2") for i in range(3)] + [good]
    report = analyze_traces(
        graphs, version_of=lambda g, n: f"runner@{n.attributes.get('runner_version')}" if n.id == "task:build" else None
    )
    assert report.requests == 4 and report.failed_requests == 3
    assert report.repeated[0].code == "device_timeout" and report.repeated[0].devices == {"runner-2": 3}
    assert report.rate_by_capability["make.build"] == {"runs": 4, "failures": 3, "rate": 0.75}
    assert report.rate_by_plugin_version["runner@1.0"]["runs"] == 4

    ledger = Ledger(clock=lambda: 0.0)
    ledger.record(
        "u", "b1", [Proposal("p1", "device_timeout", "Warm the cache", [], "CI settings", capability="make.build")]
    )
    out = ledger.evaluate([bad, *graphs])[0]
    assert (out.status, out.later_runs, out.recurrences) == ("recurred", 4, 3)

    view = graph_view(bad, max_nodes=4)  # goal and tasks first: the failure is never cut
    assert view["truncated"] and "task:build" in view["failures"] and len(view["nodes"]) == 4
