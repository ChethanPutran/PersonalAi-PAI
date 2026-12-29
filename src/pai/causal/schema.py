"""PAI's span vocabulary for the pai-causal graph builder (``PAI_SCHEMA``) and the graph builders that use it.

The engine (``pai_causal``) is generic; this says which of PAI's spans are tasks (``dag.task:*``), the plan
(``dag.execute``), decisions (``router.resolve``, ``orchestrator.route``, ``device_selector``), the state snapshot
(``state.snapshot``) and a replan (``orchestrator.replan``), and adds PAI's runtime-task LIFECYCLE edges.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from pai_causal import builder as engine
from pai_causal.builder import EventLike
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalEdge, EdgeType
from pai_causal.schema import BuildContext, TraceSchema

TASK_PREFIX = "dag.task:"
DECISION_PREFIXES = ("router.resolve", "orchestrator.route", "device_selector")
ROUTER_DECISION = "router.resolve"
STATE_SPAN = "state.snapshot"
PLAN_SPAN = "dag.execute"
REPLAN_SPAN = "orchestrator.replan"
CONFIRM_SPAN = "task.confirm"
# Copies of pai.tasks.models' texts (the analysis imports nothing of the runtime; a test keeps them equal).
TASK_CANCELLED = "Task cancelled"
CANCELLED_FROM_OUTSIDE = "CancelledError"  # how a span records an asyncio cancellation (`<type>: <text>`)
CONFIRMATION_DENIED = "User denied confirmation"
TASK_CREATE, TASK_SUBMIT, TASK_EXECUTE = "task.create", "task.submit", "task.execute"
RUNTIME_STAGE = (TASK_CREATE, TASK_SUBMIT, TASK_EXECUTE)  # spans whose `task_id` is the RUNTIME task id


def add_lifecycle_edges(graph: CausalGraph, ctx: BuildContext) -> None:
    """Creating a runtime task and running it happen in two different branches of the call tree (task_runner.create_task
    and task_runner.submit_task are siblings), so the call stack alone never links them. Both carry the runtime task id
    (`runtime_task_id`; older traces: `task_id` on task.* spans): task.create -> task.submit (or task.execute when it
    was never submitted separately). Same id = verified identity, evidence verified_dependency."""
    created: dict[str, list[str]] = {}
    submitted: dict[str, list[str]] = {}
    executed: dict[str, list[str]] = {}
    buckets = {TASK_CREATE: created, TASK_SUBMIT: submitted, TASK_EXECUTE: executed}
    for span_id in ctx.span_ids():
        name = ctx.event(span_id).get("name") or ""
        attrs = ctx.attributes(span_id)
        rid = attrs.get("runtime_task_id") or (attrs.get("task_id") if name in RUNTIME_STAGE else None)
        if not rid or span_id not in ctx.node_of:
            continue
        bucket = buckets.get(name)
        if bucket is not None:
            bucket.setdefault(str(rid), []).append(ctx.node_of[span_id])
    for rid, sources in created.items():
        for target in submitted.get(rid) or executed.get(rid) or []:
            for source in sources:
                graph.add_edge(CausalEdge(source, target, EdgeType.LIFECYCLE))


PAI_SCHEMA = TraceSchema(
    task_prefixes=(TASK_PREFIX,),
    plan_span=PLAN_SPAN,
    decision_prefixes=DECISION_PREFIXES,
    state_span=STATE_SPAN,
    replan_span=REPLAN_SPAN,
    edge_hooks=(add_lifecycle_edges,),
)


class GraphBuilder(engine.GraphBuilder):
    """The pai-causal graph builder reading PAI's span names (``PAI_SCHEMA``) unless told otherwise."""

    def __init__(self, schema: TraceSchema = PAI_SCHEMA) -> None:
        super().__init__(schema)


def build_graph(events: Iterable[EventLike]) -> CausalGraph:
    """The causal graph of one PAI trace's events."""
    return engine.build_graph(events, PAI_SCHEMA)


def build_graph_from_file(path: str | Path) -> CausalGraph:
    """The causal graph of one PAI trace file (`data/traces/<day>/<trace_id>.jsonl`)."""
    return engine.build_graph_from_file(path, PAI_SCHEMA)
