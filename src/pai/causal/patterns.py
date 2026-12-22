"""Cross-request patterns over PAI traces: ``pai_causal.patterns.analyze_traces`` with PAI's rules, and the plugin
version read from the router's decision record (``plugin_id@plugin_version`` of the chosen candidate)."""

from __future__ import annotations

from collections.abc import Iterable

from pai.causal.analyzer import PAI_RULES
from pai.causal.schema import ROUTER_DECISION
from pai_causal import patterns as engine
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalNode, NodeKind
from pai_causal.patterns import DEFAULT_MIN_REPEAT, PatternReport


def plugin_version(graph: CausalGraph, task_node: CausalNode) -> str | None:
    """`plugin@version` of the first candidate the router recorded under a task, or None."""
    for n in graph.descendants(task_node.id):
        if n.kind == NodeKind.DECISION and n.name.startswith(ROUTER_DECISION):
            cands = (n.attributes.get("decision") or {}).get("candidates") or []
            if cands and isinstance(cands[0], dict) and cands[0].get("plugin_id"):
                return f"{cands[0]['plugin_id']}@{cands[0].get('plugin_version') or '?'}"
    return None


def analyze_traces(graphs: Iterable[CausalGraph], min_repeat: int = DEFAULT_MIN_REPEAT) -> PatternReport:
    """Repeated causes and failure rates per capability, device and plugin version over many PAI traces."""
    return engine.analyze_traces(graphs, min_repeat, rules=PAI_RULES, version_of=plugin_version)
