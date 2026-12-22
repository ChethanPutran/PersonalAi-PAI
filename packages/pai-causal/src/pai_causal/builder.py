"""Build a CausalGraph from one stored trace (the events of one ``<trace_id>.jsonl`` file written by pai-trace).

Offline and read-only. What it can know from a trace:
  * the call stack (parent span -> child span)      -> TRIGGERED, evidence verified_dependency
  * the plan's edges (each task's ``depends_on``)    -> DEPENDS_ON, evidence verified_dependency
  * a task's record of the outputs it read            -> CONSUMED (data lineage)
  * a replan span (failed step -> its replacement)    -> REPLACED_BY
  * tool / LLM / error events inside a span          -> OBSERVATION / OPERATION nodes
Which spans are tasks, decisions, the plan or the state snapshot is said by a ``TraceSchema`` (``DEFAULT_SCHEMA`` unless
one is given); an application adds its own edges through the schema's ``edge_hooks``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from pai_causal.graph import CausalGraph
from pai_causal.models import CausalEdge, CausalNode, EdgeType, NodeKind, NodeStatus
from pai_causal.schema import DEFAULT_SCHEMA, BuildContext, TraceSchema
from pai_trace.events import EventKind, TraceEvent

ROOT = "root"
POINT_EVENTS = (EventKind.TOOL_RESULT, EventKind.LLM_RESPONSE, EventKind.ERROR)

#: A trace event as pai-trace writes it: a ``TraceEvent``, or the dict of one (a line of a trace file).
EventLike = TraceEvent | Mapping[str, Any]


def load_events(path: str | Path) -> list[dict[str, Any]]:
    """Read a trace file. Unreadable lines are skipped, never fatal (a trace may be cut off mid-write)."""
    events: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def build_graph(events: Iterable[EventLike], schema: TraceSchema = DEFAULT_SCHEMA) -> CausalGraph:
    """The causal graph of one trace's events."""
    return GraphBuilder(schema).build(events)


def build_graph_from_file(path: str | Path, schema: TraceSchema = DEFAULT_SCHEMA) -> CausalGraph:
    """The causal graph of one trace file."""
    return GraphBuilder(schema).build(load_events(path))


def _as_dict(ev: EventLike) -> dict[str, Any]:
    return dict(ev) if isinstance(ev, Mapping) else ev.to_dict()


class GraphBuilder:
    """Turns trace events into a CausalGraph, reading span names and attributes through a ``TraceSchema``."""

    def __init__(self, schema: TraceSchema = DEFAULT_SCHEMA) -> None:
        self.schema = schema

    def _kind_of(self, name: str) -> NodeKind:
        if self.schema.state_span is not None and name == self.schema.state_span:
            return NodeKind.STATE
        if self.schema.is_task(name):
            return NodeKind.TASK
        if self.schema.is_decision(name):
            return NodeKind.DECISION
        return NodeKind.OPERATION

    def build(self, raw_events: Iterable[EventLike]) -> CausalGraph:
        """Build the graph. Events may come in any order (they are sorted by timestamp)."""
        events = sorted((_as_dict(e) for e in raw_events), key=lambda e: e.get("timestamp") or 0.0)
        graph = CausalGraph(
            trace_id=next((e.get("trace_id") for e in events if e.get("trace_id")), "") or "", schema=self.schema
        )

        starts: dict[str, dict[str, Any]] = {}
        ends: dict[str, dict[str, Any]] = {}
        point_events: list[dict[str, Any]] = []
        trace_start: dict[str, Any] | None = None
        trace_end: dict[str, Any] | None = None
        for ev in events:
            kind = ev.get("kind")
            if kind == EventKind.TRACE_START:
                trace_start = ev
            elif kind == EventKind.TRACE_END:
                trace_end = ev
            elif kind == EventKind.SPAN_START:
                starts.setdefault(ev["span_id"], ev)
            elif kind == EventKind.SPAN_END:
                ends[ev["span_id"]] = ev
            elif kind in POINT_EVENTS:
                point_events.append(ev)

        self._add_root(graph, trace_start, trace_end)

        # span id -> node id; spans that are the 2nd+ attempt of a task get "task:<id>#<n>"
        node_of: dict[str, str] = {ROOT: ROOT}
        attempts: dict[str, list[str]] = {}
        for span_id in sorted(
            set(starts) | set(ends), key=lambda s: (starts.get(s) or ends[s]).get("timestamp") or 0.0
        ):
            start, end = starts.get(span_id), ends.get(span_id)
            node = self._span_node(span_id, start, end, attempts)
            graph.add_node(node)
            node_of[span_id] = node.id

        for span_id in set(starts) | set(ends):
            parent = (starts.get(span_id) or ends[span_id]).get("parent_span_id") or ROOT
            graph.add_edge(CausalEdge(node_of.get(parent, ROOT), node_of[span_id], EdgeType.TRIGGERED))

        ctx = BuildContext(self.schema, starts, ends, node_of, attempts)
        self._add_plan_edges(graph, ctx)
        self._add_lineage_edges(graph, attempts)
        self._add_replan_edges(graph, ctx)
        for hook in self.schema.edge_hooks:
            hook(graph, ctx)
        self._add_point_events(graph, point_events, node_of)
        self._mark_side_effects(graph, ctx, (trace_end or {}).get("timestamp"))
        return graph

    # ---- pieces ----

    def _add_root(self, graph: CausalGraph, start: dict[str, Any] | None, end: dict[str, Any] | None) -> None:
        attrs = dict((start or {}).get("attributes") or {})
        status = NodeStatus.OK
        error = (end or {}).get("error")
        if end is None:
            status = NodeStatus.UNFINISHED
        elif error or ((end.get("attributes") or {}).get("status") == "failed"):
            status = NodeStatus.FAILED
        graph.add_node(
            CausalNode(
                id=ROOT,
                kind=NodeKind.GOAL,
                name=(start or {}).get("name") or "request",
                status=status,
                started_at=(start or {}).get("timestamp"),
                duration_ms=(end or {}).get("duration_ms"),
                error=error,
                attributes=attrs,
            )
        )

    def _span_node(
        self, span_id: str, start: dict[str, Any] | None, end: dict[str, Any] | None, attempts: dict[str, list[str]]
    ) -> CausalNode:
        schema = self.schema
        base = end or start or {}
        name = base.get("name") or span_id
        attrs = dict((end or start or {}).get("attributes") or {})
        kind = self._kind_of(name)
        node_id = span_id
        if kind == NodeKind.TASK and attrs.get(schema.task_id_attribute):
            tid = str(attrs[schema.task_id_attribute])
            n = len(attempts.setdefault(tid, [])) + 1
            node_id = f"task:{tid}" if n == 1 else f"task:{tid}#{n}"
            if n > 1:
                attrs["attempt"] = n
            attempts[tid].append(node_id)

        error = (end or {}).get("error")
        result = attrs.get(schema.result_attribute)
        if not error and kind == NodeKind.TASK and isinstance(result, dict) and result.get("success") is False:
            error = result.get("error") or "task reported success=false"
        status = NodeStatus.UNFINISHED if end is None else NodeStatus.FAILED if error else NodeStatus.OK
        return CausalNode(
            id=node_id,
            kind=kind,
            name=name,
            status=status,
            started_at=(start or end or {}).get("timestamp"),
            duration_ms=(end or {}).get("duration_ms"),
            error=error,
            attributes=attrs,
        )

    def _add_plan_edges(self, graph: CausalGraph, ctx: BuildContext) -> None:
        schema = self.schema
        if schema.plan_span is None:
            return
        attempts = ctx.attempts
        for span_id in ctx.span_ids():
            ev = ctx.event(span_id)
            if ev.get("name") != schema.plan_span:
                continue
            plan_node = ctx.node_of[span_id]
            specs = [
                s
                for s in (ev.get("attributes") or {}).get(schema.plan_tasks_attribute) or []
                if isinstance(s, dict) and s.get(schema.spec_id_key)
            ]
            # specs that never got a span: planned but not run
            for spec in specs:
                tid = str(spec[schema.spec_id_key])
                if tid not in attempts:
                    node = graph.add_node(
                        CausalNode(
                            id=f"task:{tid}",
                            kind=NodeKind.TASK,
                            name=schema.task_name(spec.get(schema.spec_capability_key)),
                            status=NodeStatus.SKIPPED,
                            attributes={schema.task_id_attribute: tid, schema.spec_attribute: spec},
                        )
                    )
                    attempts[tid] = [node.id]
                    graph.add_edge(CausalEdge(plan_node, node.id, EdgeType.TRIGGERED))
            for spec in specs:
                tid = str(spec[schema.spec_id_key])
                unknown = []
                for dep in spec.get(schema.spec_depends_key) or []:
                    dep = str(dep)
                    if dep not in attempts:
                        unknown.append(dep)
                        continue
                    for target in attempts[tid]:
                        graph.add_edge(CausalEdge(attempts[dep][-1], target, EdgeType.DEPENDS_ON))
                first = graph.node(attempts[tid][0])
                if unknown and first is not None:
                    first.attributes["unknown_deps"] = unknown
            for ids in attempts.values():
                first_node = graph.node(ids[0])
                if first_node is None:
                    continue
                if first_node.status == NodeStatus.SKIPPED:
                    bad = [
                        p.id
                        for p in graph.parents(first_node.id, [EdgeType.DEPENDS_ON])
                        if p.status in (NodeStatus.FAILED, NodeStatus.SKIPPED)
                    ]
                    first_node.error = f"not run: dependency failed: {bad}" if bad else "not run"

    def _add_replan_edges(self, graph: CausalGraph, ctx: BuildContext) -> None:
        """A replan span names the steps it replaced and the steps it ran instead: failed step -> replacement,
        REPLACED_BY, verified (the application did exactly that). Only steps that exist in the trace get an edge; ids a
        span names but the trace never shows are ignored."""
        schema = self.schema
        if schema.replan_span is None:
            return
        attempts = ctx.attempts
        for span_id in ctx.span_ids():
            if ctx.event(span_id).get("name") != schema.replan_span:
                continue
            attrs = ctx.attributes(span_id)
            failed = [str(i) for i in attrs.get(schema.replan_failed_attribute) or [] if str(i) in attempts]
            replacement = [str(i) for i in attrs.get(schema.replan_replacement_attribute) or [] if str(i) in attempts]
            for f in failed:
                replaced = graph.node(attempts[f][-1])
                if replaced is not None:
                    replaced.attributes["replaced_by"] = replacement
                for r in replacement:
                    graph.add_edge(CausalEdge(attempts[f][-1], attempts[r][0], EdgeType.REPLACED_BY))

    def _add_lineage_edges(self, graph: CausalGraph, attempts: dict[str, list[str]]) -> None:
        """A task's inputs record says which earlier task's output it really consumed. Producer -> consumer, CONSUMED,
        verified: the value was read, not just awaited."""
        schema = self.schema
        for ids in list(attempts.values()):
            for node_id in ids:
                consumer = graph.node(node_id)
                if consumer is None:
                    continue
                for item in consumer.attributes.get(schema.inputs_attribute) or []:
                    source = item.get(schema.input_source_key) if isinstance(item, dict) else None
                    producer = attempts.get(str(source)) if isinstance(item, dict) else None
                    if producer:
                        graph.add_edge(CausalEdge(producer[-1], node_id, EdgeType.CONSUMED))

    def _mark_side_effects(self, graph: CausalGraph, ctx: BuildContext, trace_end_at: float | None) -> None:
        """Flag work done for its effect only (publish, persist, store): nothing reads its result, so it is not part of
        the flow that produced the reply. Sets `attributes.side_effect` and `attributes.side_effect_by`: `marked` (the
        span says `<side_effect_attribute>=True`), `after_trace_end` (it started after the request ended) or `parent`
        (a child of a side effect)."""
        starts, ends, marker = ctx.starts, ctx.ends, self.schema.side_effect_attribute

        def reason(span_id: str, parent: str | None) -> str | None:
            ev = starts.get(span_id) or ends.get(span_id) or {}
            if any((e.get(span_id, {}).get("attributes") or {}).get(marker) is True for e in (starts, ends)):
                return "marked"
            if parent in found:
                return "parent"
            ts = ev.get("timestamp")
            if trace_end_at is not None and ts is not None and ts > trace_end_at:
                return "after_trace_end"
            return None

        found: dict[str, str] = {}
        for span_id in sorted(
            set(starts) | set(ends), key=lambda s: (starts.get(s) or ends[s]).get("timestamp") or 0.0
        ):
            why = reason(span_id, (starts.get(span_id) or ends[span_id]).get("parent_span_id"))
            if why:
                found[span_id] = why
        for span_id, why in found.items():
            node = graph.node(ctx.node_of.get(span_id, ""))
            if node is not None:
                node.attributes["side_effect"] = True
                node.attributes["side_effect_by"] = why

    def _add_point_events(self, graph: CausalGraph, events: list[dict[str, Any]], node_of: dict[str, str]) -> None:
        for i, ev in enumerate(events):
            owner = node_of.get(ev.get("span_id") or ROOT, ROOT)
            error = ev.get("error")
            if ev["kind"] == EventKind.LLM_RESPONSE:
                kind, edge = NodeKind.OPERATION, EdgeType.TRIGGERED
            else:
                kind, edge = NodeKind.OBSERVATION, EdgeType.PRODUCED
            node = graph.add_node(
                CausalNode(
                    id=f"{owner}:ev{i}",
                    kind=kind,
                    name=ev.get("name") or ev["kind"],
                    status=NodeStatus.FAILED if error else NodeStatus.OK,
                    started_at=ev.get("timestamp"),
                    duration_ms=ev.get("duration_ms"),
                    error=error,
                    attributes=dict(ev.get("attributes") or {}),
                )
            )
            graph.add_edge(CausalEdge(owner, node.id, edge))
