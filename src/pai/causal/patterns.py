"""Cross-request patterns, read-only from stored traces: which cause repeats, on which device and capability, and the
failure rate per capability, device and plugin version. Built from the same `diagnose` as a single request, so nothing
here can name a cause the evidence of one request does not contain."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from pai.causal.analyzer import _capability, _device_of, diagnose, failure_origins
from pai.causal.graph import CausalGraph
from pai.causal.models import NodeKind, NodeStatus

DEFAULT_MIN_REPEAT = 3


@dataclass
class Repeat:
    code: str
    count: int
    devices: Dict[str, int]
    capabilities: Dict[str, int]


@dataclass
class PatternReport:
    requests: int
    failed_requests: int
    repeated: List[Repeat] = field(default_factory=list)          # same cause >= min_repeat times, most frequent first
    unexplained: int = 0                                          # failures the analyzer could not explain
    rate_by_capability: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    rate_by_device: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    rate_by_plugin_version: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _bump(table: Dict[str, Dict[str, Any]], key: str, failed: bool) -> None:
    row = table.setdefault(key, {"runs": 0, "failures": 0, "rate": 0.0})
    row["runs"] += 1
    row["failures"] += int(failed)
    row["rate"] = round(row["failures"] / row["runs"], 3)


def _plugin_version(graph: CausalGraph, task_node) -> Optional[str]:
    for n in graph.descendants(task_node.id):
        if n.kind == NodeKind.DECISION and n.name.startswith("router.resolve"):
            cands = (n.attributes.get("decision") or {}).get("candidates") or []
            if cands and isinstance(cands[0], dict) and cands[0].get("plugin_id"):
                return f"{cands[0]['plugin_id']}@{cands[0].get('plugin_version') or '?'}"
    return None


def analyze_traces(graphs: Iterable[CausalGraph], min_repeat: int = DEFAULT_MIN_REPEAT) -> PatternReport:
    graphs = list(graphs)
    report = PatternReport(requests=len(graphs), failed_requests=0)
    causes: Dict[str, Tuple[int, Dict[str, int], Dict[str, int]]] = {}
    for g in graphs:
        for n in g.nodes:
            if n.kind == NodeKind.TASK and n.status in (NodeStatus.OK, NodeStatus.FAILED):
                failed = n.status == NodeStatus.FAILED
                _bump(report.rate_by_capability, _capability(n), failed)
                device = _device_of(g, n)
                if device:
                    _bump(report.rate_by_device, device, failed)
                version = _plugin_version(g, n)
                if version:
                    _bump(report.rate_by_plugin_version, version, failed)
        if not g.failures():
            continue
        report.failed_requests += 1
        for origin in failure_origins(g):
            d = diagnose(g, origin.id)
            if d.root_cause is None:
                report.unexplained += 1
                continue
            failed_node = g.node(d.root_cause.node_id)
            count, devs, caps = causes.setdefault(d.root_cause.code, (0, {}, {}))
            device = _device_of(g, failed_node) if failed_node else None
            cap = _capability(g.node(d.failure_id)) if g.node(d.failure_id) else "?"
            if device:
                devs[device] = devs.get(device, 0) + 1
            caps[cap] = caps.get(cap, 0) + 1
            causes[d.root_cause.code] = (count + 1, devs, caps)
    report.repeated = sorted((Repeat(code, c, devs, caps) for code, (c, devs, caps) in causes.items() if c >= min_repeat),
                             key=lambda r: -r.count)
    return report
