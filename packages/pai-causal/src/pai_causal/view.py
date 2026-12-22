"""Bounded, JSON-ready views of a graph and a diagnosis, for the API and the admin page (stdlib only).

The trace already holds redacted values; this only bounds the size: at most MAX_NODES nodes (failures, their causes and
the rest, in that order), long strings cut, big attribute dicts reduced to their key names.
"""

from __future__ import annotations

import json
from typing import Any

from pai_causal.analyzer import DATA_EDGES, Diagnosis
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalNode, NodeKind

MAX_NODES = 400
MAX_EDGES = 1200
MAX_ATTR_BYTES = 2000
MAX_TEXT = 300


def _cut(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "…"
    return value


def _slim(node: CausalNode) -> dict[str, Any]:
    d = node.to_dict()
    d["error"] = _cut(d.get("error"))
    attrs = d.get("attributes") or {}
    try:
        size = len(json.dumps(attrs, default=str))
    except (TypeError, ValueError):
        size = MAX_ATTR_BYTES + 1
    d["attributes"] = (
        {k: _cut(v) for k, v in attrs.items() if not isinstance(v, (dict, list))} | {"_keys": sorted(attrs)}
        if size > MAX_ATTR_BYTES
        else attrs
    )
    return d


def graph_view(graph: CausalGraph, *, max_nodes: int = MAX_NODES) -> dict[str, Any]:
    """The graph as JSON, at most `max_nodes` nodes: failures and their causes first, then goal and tasks, then the rest."""
    nodes = graph.nodes
    important: set[str] = set()
    for f in graph.failures():
        important.add(f.id)
        important.update(a.id for a in graph.ancestors(f.id, DATA_EDGES))
    for n in nodes:
        if n.kind in (NodeKind.GOAL, NodeKind.TASK):
            important.add(n.id)
    ordered: list[CausalNode] = sorted(nodes, key=lambda n: (n.id not in important, n.started_at or 0.0))
    keep = ordered[:max_nodes]
    keep_ids = {n.id for n in keep}
    edges = [e.to_dict() for e in graph.edges if e.source in keep_ids and e.target in keep_ids][:MAX_EDGES]
    return {
        "trace_id": graph.trace_id,
        "nodes": [_slim(n) for n in keep],
        "edges": edges,
        "failures": [n.id for n in graph.failures() if n.id in keep_ids],
        "truncated": len(nodes) > len(keep) or len(graph.edges) > len(edges),
        "total_nodes": len(nodes),
        "total_edges": len(graph.edges),
    }


def diagnosis_view(diagnosis: Diagnosis) -> dict[str, Any]:
    """A diagnosis as JSON, at most 10 alternatives."""
    d: dict[str, Any] = diagnosis.to_dict()
    d["alternatives"] = d["alternatives"][:10]
    return d
