"""Cross-request patterns, read-only from stored traces: which cause repeats, on which device and capability, and the
failure rate per capability, device and component version. Built from the same `diagnose` as a single request, so nothing
here can name a cause the evidence of one request does not contain.

The version of what ran a task is application-specific: pass ``version_of(graph, task_node) -> "name@version" | None``
to fill ``rate_by_plugin_version`` (left empty without it)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from pai_causal.analyzer import DEFAULT_RULES, RuleSet, capability_of, device_of, diagnose, failure_origins
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalNode, NodeKind, NodeStatus

DEFAULT_MIN_REPEAT = 3

#: (graph, task node) -> "name@version" of what ran it, or None
VersionOf = Callable[[CausalGraph, CausalNode], str | None]


@dataclass
class Repeat:
    """One cause seen at least `min_repeat` times, with where it happened."""

    code: str
    count: int
    devices: dict[str, int]
    capabilities: dict[str, int]


@dataclass
class PatternReport:
    """What `analyze_traces` found over many requests."""

    requests: int
    failed_requests: int
    repeated: list[Repeat] = field(default_factory=list)  # same cause >= min_repeat times, most frequent first
    unexplained: int = 0  # failures the analyzer could not explain
    rate_by_capability: dict[str, dict[str, Any]] = field(default_factory=dict)
    rate_by_device: dict[str, dict[str, Any]] = field(default_factory=dict)
    rate_by_plugin_version: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready."""
        return asdict(self)


def _bump(table: dict[str, dict[str, Any]], key: str, failed: bool) -> None:
    row = table.setdefault(key, {"runs": 0, "failures": 0, "rate": 0.0})
    row["runs"] += 1
    row["failures"] += int(failed)
    row["rate"] = round(row["failures"] / row["runs"], 3)


def analyze_traces(
    graphs: Iterable[CausalGraph],
    min_repeat: int = DEFAULT_MIN_REPEAT,
    *,
    rules: RuleSet = DEFAULT_RULES,
    version_of: VersionOf | None = None,
) -> PatternReport:
    """Repeated causes and failure rates over many traces, each failure diagnosed with `rules`."""
    graphs = list(graphs)
    report = PatternReport(requests=len(graphs), failed_requests=0)
    causes: dict[str, tuple[int, dict[str, int], dict[str, int]]] = {}
    for g in graphs:
        for n in g.nodes:
            if n.kind == NodeKind.TASK and n.status in (NodeStatus.OK, NodeStatus.FAILED):
                failed = n.status == NodeStatus.FAILED
                _bump(report.rate_by_capability, capability_of(n, g.schema), failed)
                device = device_of(g, n)
                if device:
                    _bump(report.rate_by_device, device, failed)
                version = version_of(g, n) if version_of is not None else None
                if version:
                    _bump(report.rate_by_plugin_version, version, failed)
        if not g.failures():
            continue
        report.failed_requests += 1
        for origin in failure_origins(g):
            d = diagnose(g, origin.id, rules=rules)
            if d.root_cause is None:
                report.unexplained += 1
                continue
            failed_node = g.node(d.root_cause.node_id)
            count, devs, caps = causes.setdefault(d.root_cause.code, (0, {}, {}))
            device = device_of(g, failed_node) if failed_node else None
            failure_node = g.node(d.failure_id) if d.failure_id else None
            cap = capability_of(failure_node, g.schema) if failure_node else "?"
            if device:
                devs[device] = devs.get(device, 0) + 1
            caps[cap] = caps.get(cap, 0) + 1
            causes[d.root_cause.code] = (count + 1, devs, caps)
    report.repeated = sorted(
        (Repeat(code, c, devs, caps) for code, (c, devs, caps) in causes.items() if c >= min_repeat),
        key=lambda r: -r.count,
    )
    return report
