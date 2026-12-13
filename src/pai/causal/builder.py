"""Build a CausalGraph from one stored trace (the events in `data/traces/<day>/<trace_id>.jsonl`).

Offline and read-only: it never touches the runtime. What it can know from today's traces:
  * the call stack (parent span -> child span)      -> TRIGGERED, evidence verified_dependency
  * the plan's edges (TaskSpec.depends_on)           -> DEPENDS_ON, evidence verified_dependency
  * tool / LLM / error events inside a span          -> OBSERVATION / OPERATION nodes
Task references add CONSUMED edges (data lineage); routing decisions and the state snapshot are read by the analyzer.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from pai.causal.graph import CausalGraph
from pai.causal.models import CausalEdge, CausalNode, EdgeType, NodeKind, NodeStatus

ROOT = "root"
TASK_PREFIX = "dag.task:"
DECISION_PREFIXES = ("router.resolve", "orchestrator.route", "device_selector")
STATE_SPAN = "state.snapshot"
RUNTIME_STAGE = ("task.create", "task.submit", "task.execute")  # spans whose `task_id` is the RUNTIME task id

EventLike = Any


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


def build_graph(events: Iterable[EventLike]) -> CausalGraph:
    return GraphBuilder().build(events)


def build_graph_from_file(path: str | Path) -> CausalGraph:
    return GraphBuilder().build(load_events(path))


def _as_dict(ev: EventLike) -> dict[str, Any]:
    return dict(ev) if isinstance(ev, Mapping) else ev.to_dict()


def _kind_of(name: str) -> NodeKind:
    if name == STATE_SPAN:
        return NodeKind.STATE
    if name.startswith(TASK_PREFIX):
        return NodeKind.TASK
    if name.startswith(DECISION_PREFIXES):
        return NodeKind.DECISION
    return NodeKind.OPERATION


class GraphBuilder:
    def build(self, raw_events: Iterable[EventLike]) -> CausalGraph:
        events = sorted((_as_dict(e) for e in raw_events), key=lambda e: e.get("timestamp") or 0.0)
        graph = CausalGraph(trace_id=next((e.get("trace_id") for e in events if e.get("trace_id")), "") or "")

        starts: dict[str, dict[str, Any]] = {}
        ends: dict[str, dict[str, Any]] = {}
        point_events: list[dict[str, Any]] = []
        trace_start: dict[str, Any] | None = None
        trace_end: dict[str, Any] | None = None
        for ev in events:
            kind = ev.get("kind")
            if kind == "trace.start":
                trace_start = ev
            elif kind == "trace.end":
                trace_end = ev
            elif kind == "span.start":
                starts.setdefault(ev["span_id"], ev)
            elif kind == "span.end":
                ends[ev["span_id"]] = ev
            elif kind in ("tool.result", "llm.response", "error"):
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

        self._add_plan_edges(graph, starts, ends, node_of, attempts)
        self._add_lineage_edges(graph, attempts)
        self._add_replan_edges(graph, starts, ends, attempts)
        self._add_lifecycle_edges(graph, starts, ends, node_of)
        self._add_point_events(graph, point_events, node_of)
        self._mark_side_effects(graph, starts, ends, node_of, (trace_end or {}).get("timestamp"))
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
        base = end or start or {}
        name = base.get("name") or span_id
        attrs = dict((end or start or {}).get("attributes") or {})
        kind = _kind_of(name)
        node_id = span_id
        if kind == NodeKind.TASK and attrs.get("task_id"):
            tid = str(attrs["task_id"])
            n = len(attempts.setdefault(tid, [])) + 1
            node_id = f"task:{tid}" if n == 1 else f"task:{tid}#{n}"
            if n > 1:
                attrs["attempt"] = n
            attempts[tid].append(node_id)

        error = (end or {}).get("error")
        result = attrs.get("result")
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

    def _add_plan_edges(
        self,
        graph: CausalGraph,
        starts: dict[str, Any],
        ends: dict[str, Any],
        node_of: dict[str, str],
        attempts: dict[str, list[str]],
    ) -> None:
        for span_id in set(starts) | set(ends):
            name = (ends.get(span_id) or starts[span_id]).get("name")
            if name != "dag.execute":
                continue
            dag_node = node_of[span_id]
            specs = [
                s
                for s in ((ends.get(span_id) or starts[span_id]).get("attributes") or {}).get("tasks") or []
                if isinstance(s, dict) and s.get("id")
            ]
            # specs that never got a span: planned but not run
            for spec in specs:
                tid = str(spec["id"])
                if tid not in attempts:
                    node = graph.add_node(
                        CausalNode(
                            id=f"task:{tid}",
                            kind=NodeKind.TASK,
                            name=f"{TASK_PREFIX}{spec.get('capability')}",
                            status=NodeStatus.SKIPPED,
                            attributes={"task_id": tid, "task": spec},
                        )
                    )
                    attempts[tid] = [node.id]
                    graph.add_edge(CausalEdge(dag_node, node.id, EdgeType.TRIGGERED))
            for spec in specs:
                tid = str(spec["id"])
                unknown = []
                for dep in spec.get("depends_on") or []:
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

    def _add_replan_edges(
        self, graph: CausalGraph, starts: dict[str, Any], ends: dict[str, Any], attempts: dict[str, list[str]]
    ) -> None:
        """An `orchestrator.replan` span names the steps it replaced and the steps it ran instead (orchestrator.py
        `_replan_failed_steps`): failed step -> replacement, REPLACED_BY, verified (the orchestrator did exactly that).
        Only steps that exist in the trace get an edge; ids a span names but the trace never shows are ignored."""
        for span_id in set(starts) | set(ends):
            ev = ends.get(span_id) or starts[span_id]
            if ev.get("name") != "orchestrator.replan":
                continue
            attrs = {
                **((starts.get(span_id) or {}).get("attributes") or {}),
                **((ends.get(span_id) or {}).get("attributes") or {}),
            }
            failed = [str(i) for i in attrs.get("failed_steps") or [] if str(i) in attempts]
            replacement = [str(i) for i in attrs.get("replacement_steps") or [] if str(i) in attempts]
            for f in failed:
                replaced = graph.node(attempts[f][-1])
                if replaced is not None:
                    replaced.attributes["replaced_by"] = replacement
                for r in replacement:
                    graph.add_edge(CausalEdge(attempts[f][-1], attempts[r][0], EdgeType.REPLACED_BY))

    def _add_lineage_edges(self, graph: CausalGraph, attempts: dict[str, list[str]]) -> None:
        """Task references: a task span's `inputs` records say which earlier task's output it really consumed
        (planning/references.py). Producer -> consumer, CONSUMED, verified: the value was read, not just awaited."""
        for ids in list(attempts.values()):
            for node_id in ids:
                consumer = graph.node(node_id)
                if consumer is None:
                    continue
                for item in consumer.attributes.get("inputs") or []:
                    producer = attempts.get(str((item or {}).get("from_task"))) if isinstance(item, dict) else None
                    if producer:
                        graph.add_edge(CausalEdge(producer[-1], node_id, EdgeType.CONSUMED))

    def _mark_side_effects(
        self,
        graph: CausalGraph,
        starts: dict[str, Any],
        ends: dict[str, Any],
        node_of: dict[str, str],
        trace_end_at: float | None,
    ) -> None:
        """Flag work done for its effect only (publish, persist, store): nothing reads its result, so it is not part of the
        flow that produced the reply. Sets `attributes.side_effect` and `attributes.side_effect_by`:
        `marked` (the span says `side_effect=True`), `after_trace_end` (it started after the request ended; also covers
        traces written before the mark existed) or `parent` (a child of a side effect)."""

        def reason(span_id: str, parent: str | None) -> str | None:
            ev = starts.get(span_id) or ends.get(span_id) or {}
            if any((e.get(span_id, {}).get("attributes") or {}).get("side_effect") is True for e in (starts, ends)):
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
            node = graph.node(node_of.get(span_id, ""))
            if node is not None:
                node.attributes["side_effect"] = True
                node.attributes["side_effect_by"] = why

    def _add_lifecycle_edges(
        self, graph: CausalGraph, starts: dict[str, Any], ends: dict[str, Any], node_of: dict[str, str]
    ) -> None:
        """Creating a runtime task and running it happen in two different branches of the call tree (task_runner.create_task
        and task_runner.submit_task are siblings), so the call stack alone never links them. Both carry the runtime task id
        (`runtime_task_id`; older traces: `task_id` on task.* spans): task.create -> task.submit (or task.execute when it
        was never submitted separately). Same id = verified identity, evidence verified_dependency."""
        created: dict[str, list[str]] = {}
        submitted: dict[str, list[str]] = {}
        executed: dict[str, list[str]] = {}
        for span_id in set(starts) | set(ends):
            base = ends.get(span_id) or starts[span_id]
            name = base.get("name") or ""
            attrs = {
                **((starts.get(span_id) or {}).get("attributes") or {}),
                **((ends.get(span_id) or {}).get("attributes") or {}),
            }
            rid = attrs.get("runtime_task_id") or (attrs.get("task_id") if name in RUNTIME_STAGE else None)
            if not rid or span_id not in node_of:
                continue
            bucket = {"task.create": created, "task.submit": submitted, "task.execute": executed}.get(name)
            if bucket is not None:
                bucket.setdefault(str(rid), []).append(node_of[span_id])
        for rid, sources in created.items():
            for target in submitted.get(rid) or executed.get(rid) or []:
                for source in sources:
                    graph.add_edge(CausalEdge(source, target, EdgeType.LIFECYCLE))

    def _add_point_events(self, graph: CausalGraph, events: list[dict[str, Any]], node_of: dict[str, str]) -> None:
        for i, ev in enumerate(events):
            owner = node_of.get(ev.get("span_id") or ROOT, ROOT)
            error = ev.get("error")
            if ev["kind"] == "llm.response":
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
