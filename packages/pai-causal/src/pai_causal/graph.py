"""A small directed graph (stdlib only) with the queries root-cause analysis needs."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from pai_causal.models import CausalEdge, CausalNode, EdgeType, NodeStatus
from pai_causal.schema import DEFAULT_SCHEMA, TraceSchema


class CausalGraph:
    """Nodes and cause -> effect edges of one trace. ``schema`` is the vocabulary it was built with (the analyzer reads
    the capability / device / state attributes through it)."""

    def __init__(self, trace_id: str = "", schema: TraceSchema = DEFAULT_SCHEMA) -> None:
        self.trace_id = trace_id
        self.schema = schema
        self._nodes: dict[str, CausalNode] = {}
        self._out: dict[str, list[CausalEdge]] = {}
        self._in: dict[str, list[CausalEdge]] = {}

    # ---- building ----

    def add_node(self, node: CausalNode) -> CausalNode:
        self._nodes[node.id] = node
        self._out.setdefault(node.id, [])
        self._in.setdefault(node.id, [])
        return node

    def add_edge(self, edge: CausalEdge) -> bool:
        """Add an edge between two existing nodes. A duplicate (same source, target, type) is ignored."""
        if edge.source not in self._nodes or edge.target not in self._nodes or edge.source == edge.target:
            return False
        if any(e.target == edge.target and e.type == edge.type for e in self._out[edge.source]):
            return False
        self._out[edge.source].append(edge)
        self._in[edge.target].append(edge)
        return True

    # ---- reading ----

    def node(self, node_id: str) -> CausalNode | None:
        return self._nodes.get(node_id)

    @property
    def nodes(self) -> list[CausalNode]:
        return list(self._nodes.values())

    @property
    def edges(self) -> list[CausalEdge]:
        return [e for out in self._out.values() for e in out]

    def parents(self, node_id: str, types: Iterable[EdgeType] | None = None) -> list[CausalNode]:
        wanted = set(types) if types else None
        return [self._nodes[e.source] for e in self._in.get(node_id, []) if wanted is None or e.type in wanted]

    def children(self, node_id: str, types: Iterable[EdgeType] | None = None) -> list[CausalNode]:
        wanted = set(types) if types else None
        return [self._nodes[e.target] for e in self._out.get(node_id, []) if wanted is None or e.type in wanted]

    def ancestors(self, node_id: str, types: Iterable[EdgeType] | None = None) -> list[CausalNode]:
        """Every node that can reach `node_id`, nearest first (breadth-first, cycle-safe)."""
        return self._walk(node_id, self.parents, types)

    def descendants(self, node_id: str, types: Iterable[EdgeType] | None = None) -> list[CausalNode]:
        """Every node `node_id` can reach, nearest first (breadth-first, cycle-safe)."""
        return self._walk(node_id, self.children, types)

    def failures(self) -> list[CausalNode]:
        """Every node whose status is FAILED (skipped ones are victims, not failures)."""
        return [n for n in self._nodes.values() if n.status == NodeStatus.FAILED]

    def _walk(
        self,
        start: str,
        step: Callable[[str, Iterable[EdgeType] | None], list[CausalNode]],
        types: Iterable[EdgeType] | None,
    ) -> list[CausalNode]:
        if start not in self._nodes:
            return []
        seen: set[str] = {start}
        order: list[CausalNode] = []
        frontier = [start]
        while frontier:
            nxt: list[str] = []
            for nid in frontier:
                for n in step(nid, types):
                    if n.id not in seen:
                        seen.add(n.id)
                        order.append(n)
                        nxt.append(n.id)
            frontier = nxt
        return order

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready: trace id, nodes, edges."""
        return {
            "trace_id": self.trace_id,
            "nodes": [n.to_dict() for n in self._nodes.values()],
            "edges": [e.to_dict() for e in self.edges],
        }
