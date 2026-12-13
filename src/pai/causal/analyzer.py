"""Root-cause analyzer: deterministic, no LLM, stdlib only (docs: src/pai/causal/README.md, Step 3).

    diagnosis = diagnose(graph)                 # the failure nearest the root
    diagnosis = diagnose(graph, "task:t3")      # a specific one (a skipped task is explained by what it waited for)

How it decides, in order:
  1. Pick the failure. None given = the failed tasks that no other failure leads to (their own failures, not victims).
  2. Collect candidate causes from small anomaly rules (one function each, below), applied to the failure and to every
     abnormal ancestor over DEPENDS_ON / CONSUMED edges.
  3. Rank: verified before circumstantial, then the earliest (furthest upstream), then by time.
     A candidate whose node has no VERIFIED path to the failure is only temporal, and is never reported as a cause.
  4. Confidence (tested in tests/causal/test_analyzer.py):
       high    one verified candidate (or a chain of them: the earliest explains the rest)
       medium  competing verified candidates on branches that do not lead to each other, or a single circumstantial one
       low     the cause is only temporal (no verified path)
       unknown nothing in the evidence explains the failure; `root_cause` is None and the raw error is the evidence
Strength: `verified` = recorded by the component that made the decision, or the failing step's own error text;
`circumstantial` = state at planning time that makes it plausible (a device was offline) but nothing recorded it as the reason.
It never reports a cause the evidence does not contain. The code/message/hint vocabulary mirrors
`pai.plugins.operations.describe_failure` (device_offline, device_timeout, permission_needed, incompatible_version,
no_space) but is copied, not imported: this package must stay free of the runtime.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from pai.causal.graph import CausalGraph
from pai.causal.models import CausalEdge, CausalNode, EdgeType, Evidence, NodeKind, NodeStatus

DATA_EDGES = (EdgeType.DEPENDS_ON, EdgeType.CONSUMED)
VERIFIED = (Evidence.VERIFIED_DEPENDENCY, Evidence.VERIFIED_CAUSAL)
INSTANT_MS = 5.0  # a device task that "finished" faster did not really run
INSTANT_EXEMPT = ("chat.", "task.", "schedule.", "watch.", "transfer.status", "transfer.cancel", "llm_reason")

# code -> (plain message, what to do). Same words as pai.plugins.operations where the code is shared.
MESSAGES: dict[str, tuple[str, str]] = {
    "permission_needed": (
        "The device needs you to allow a permission before the plugin can be used.",
        "Open the PAI app on that device and allow the permission the plugin asks for.",
    ),
    "plugin_not_installed": (
        "The plugin is not installed and enabled on any of your online devices.",
        "Install the plugin on a device and enable it (Plugins screen).",
    ),
    "incompatible_version": (
        "This plugin version can't run on that device.",
        "Update the PAI app on the device, or install an older plugin version.",
    ),
    "no_capability": (
        "No device you own offers what this step needed.",
        "Install a plugin that provides it, or bring the device that has it online.",
    ),
    "device_offline": (
        "The device was offline.",
        "Open the PAI app on that device, make sure it is connected, then try again.",
    ),
    "device_timeout": ("The device took too long to finish.", "Check its network connection and try again."),
    "no_space": ("The device ran out of storage.", "Free some space on that device and try again."),
    "remote_access_off": (
        "Remote use is switched off on that device, so a request from another device cannot run there.",
        "Turn on remote use for that device in Settings > Devices, or run the request on the device itself.",
    ),
    "file_access_denied": (
        "The device refused access to that file or folder.",
        "Allow the folder in the Files plugin settings on that device.",
    ),
    "reference_failed": (
        "A value this step needed from an earlier step could not be passed on.",
        "Look at the earlier step's result; the step that produces the value may need to change.",
    ),
    "nothing_ran": (
        "An earlier step finished almost instantly, so it probably did not do anything.",
        "Check that step's result and the device it ran on.",
    ),
    "declined": (
        "The step needed your approval and it was declined or timed out.",
        "Approve it when asked, or ask again.",
    ),
}

# raw error text -> code. First match wins; every pattern is anchored to something a component really says.
ERROR_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"permission (not allowed|denied by the user|needed|not granted)|not allowed on the device", re.I),
        "permission_needed",
    ),
    (re.compile(r"eacces|permission denied|access is denied", re.I), "file_access_denied"),
    (re.compile(r"not connected|disconnected|offline|could not reach", re.I), "device_offline"),
    (re.compile(r"timed? ?out|timeout|did not respond", re.I), "device_timeout"),
    (re.compile(r"no space|disk full|out of storage|enospc", re.I), "no_space"),
    (re.compile(r"declined|rejected by the user|confirmation (timed out|denied)", re.I), "declined"),
    (re.compile(r"incompatible|requires app|minappversion", re.I), "incompatible_version"),
]
REJECTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"permission not allowed", re.I), "permission_needed"),
    (re.compile(r"not installed", re.I), "plugin_not_installed"),
    (re.compile(r"device offline", re.I), "device_offline"),
    (re.compile(r"incompatible|unknown to server|requires", re.I), "incompatible_version"),
]


@dataclass
class Cause:
    code: str
    message: str
    hint: str
    node_id: str
    rule: str
    strength: str  # "verified" | "circumstantial" | "temporal" (never a root cause)
    evidence: list[str] = field(default_factory=list)
    path: list[str] = field(default_factory=list)  # node ids from the cause to the failure (verified edges)
    facts: dict[str, str] = field(default_factory=dict)  # structured details a replay needs (device, plugin, reason)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Diagnosis:
    trace_id: str
    failure_id: str | None
    root_cause: Cause | None
    confidence: str  # high | medium | low | unknown
    evidence: list[str]
    alternatives: list[Cause]
    unknown: bool
    summary: str
    also_failed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _cause(code: str, node_id: str, rule: str, strength: str, evidence: list[str]) -> Cause:
    message, hint = MESSAGES.get(code, ("The step failed.", ""))
    return Cause(
        code=code, message=message, hint=hint, node_id=node_id, rule=rule, strength=strength, evidence=evidence
    )


# ------------------------------------------------------------------ graph helpers


def _data_ancestors(graph: CausalGraph, node_id: str) -> list[CausalNode]:
    return graph.ancestors(node_id, DATA_EDGES)


def _verified_path(graph: CausalGraph, source: str, target: str) -> list[str] | None:
    """Node ids of a path source -> target that uses only verified edges (None = no such path)."""
    if source == target:
        return [source]
    out: dict[str, list[CausalEdge]] = {}
    for e in graph.edges:
        if e.evidence in VERIFIED:
            out.setdefault(e.source, []).append(e)
    seen, queue = {source}, [[source]]
    while queue:
        path = queue.pop(0)
        for e in out.get(path[-1], []):
            if e.target == target:
                return [*path, target]
            if e.target not in seen:
                seen.add(e.target)
                queue.append([*path, e.target])
    return None


def _snapshot(graph: CausalGraph) -> dict[str, Any]:
    for n in graph.nodes:
        if n.kind == NodeKind.STATE and isinstance(n.attributes.get("snapshot"), dict):
            snap: dict[str, Any] = n.attributes["snapshot"]
            return snap
    return {}


def _subtree(graph: CausalGraph, node_id: str) -> list[CausalNode]:
    return graph.descendants(node_id, (EdgeType.TRIGGERED, EdgeType.PRODUCED))


def _capability(node: CausalNode) -> str:
    return str(
        node.attributes.get("capability")
        or (node.attributes.get("task") or {}).get("capability")
        or node.name.split(":", 1)[-1]
    )


def _device_of(graph: CausalGraph, node: CausalNode) -> str | None:
    for n in [node, *_subtree(graph, node.id)]:
        if n.attributes.get("device_id"):
            return str(n.attributes["device_id"])
    return None


def _attempts(graph: CausalGraph, node: CausalNode) -> int:
    base = node.id.split("#", 1)[0]
    return sum(1 for n in graph.nodes if n.id == base or n.id.startswith(base + "#"))


# ------------------------------------------------------------------ anomaly rules (one small function each)
Rule = Callable[[CausalGraph, CausalNode], list[Cause]]


def rule_error_text(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """The step's own error, mapped to a code. Skipped steps carry a derived message, not an error of their own."""
    if node.status != NodeStatus.FAILED or not node.error:
        return []
    for pattern, code in ERROR_PATTERNS:
        if pattern.search(node.error):
            return [_cause(code, node.id, "error_text", "verified", [f"{node.id} failed with: {node.error}"])]
    return []


def rule_router_rejections(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """The router found no target: say why from what it recorded (decision.rejected), else that nothing offers it."""
    out: list[Cause] = []
    for d in [*_subtree(graph, node.id), node]:
        if d.kind != NodeKind.DECISION or not d.name.startswith("router.resolve"):
            continue
        decision = d.attributes.get("decision") or {}
        count = d.attributes.get("candidate_count")
        if count not in (0, None) or decision.get("candidates"):
            continue
        if count is None and not decision:
            continue
        rejected = [r for r in decision.get("rejected") or [] if isinstance(r, dict)]
        for r in rejected:
            reason = str(r.get("reason") or "")
            code = next((c for p, c in REJECTION_PATTERNS if p.search(reason)), None)
            if code:
                cause = _cause(
                    code,
                    d.id,
                    "router_rejection",
                    "verified",
                    [
                        f"router.resolve for {_capability(node)}: {r.get('plugin')} on {r.get('device')} left out: {reason}"
                    ],
                )
                cause.facts = {"device": str(r.get("device")), "plugin": str(r.get("plugin")), "reason": reason}
                out.append(cause)
        if not out:
            out.append(
                _cause(
                    "no_capability",
                    d.id,
                    "router_no_candidates",
                    "verified",
                    [f"router.resolve for {_capability(node)} found 0 candidates and recorded no rejection"],
                )
            )
    return out


def rule_device_state(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """Device state at planning time. Plausible, not proof: nothing recorded it as the reason, so circumstantial."""
    if node.kind != NodeKind.TASK or node.status != NodeStatus.FAILED:
        return []
    device_id = _device_of(graph, node)
    snap = _snapshot(graph)
    row = next((d for d in snap.get("devices") or [] if isinstance(d, dict) and d.get("id") == device_id), None)
    if not device_id or row is None:
        return []
    out: list[Cause] = []
    if row.get("status") not in (None, "online", "connected"):
        out.append(
            _cause(
                "device_offline",
                node.id,
                "device_state",
                "circumstantial",
                [f"state.snapshot: device {row.get('name') or device_id} was {row.get('status')} at planning time"],
            )
        )
    source = snap.get("source_device_id")
    if row.get("allow_remote_invoke") is False and source and source != device_id:
        out.append(
            _cause(
                "remote_access_off",
                node.id,
                "device_state",
                "circumstantial",
                [
                    f"state.snapshot: remote use is off on {row.get('name') or device_id} and the request came from another device"
                ],
            )
        )
    return out


def rule_reference_error(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    code = node.attributes.get("reference_error")
    if not code:
        return []
    cause = _cause(
        "reference_failed",
        node.id,
        "reference_error",
        "verified",
        [f"{node.id} could not resolve a task reference: {code}"],
    )
    if code == "reference_needs_transfer":
        cause.hint = "Turn on orchestration.task_reference_file_staging, or run both steps on the same device."
    return [cause]


def rule_instant_upstream(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """An OK step that took almost no time did not really run (test.md section 8). Circumstantial."""
    if node.kind != NodeKind.TASK or node.status != NodeStatus.OK or node.duration_ms is None:
        return []
    cap = _capability(node)
    if node.duration_ms >= INSTANT_MS or cap.startswith(INSTANT_EXEMPT) or not _device_of_task(node):
        return []
    return [
        _cause(
            "nothing_ran",
            node.id,
            "instant_completion",
            "circumstantial",
            [f"{node.id} ({cap}) completed in {node.duration_ms:g} ms on a device: nothing probably ran"],
        )
    ]


def _device_of_task(node: CausalNode) -> bool:
    return bool(node.attributes.get("device_id") or (node.attributes.get("result") or {}).get("device_id"))


FAILURE_RULES: tuple[Rule, ...] = (rule_error_text, rule_router_rejections, rule_device_state, rule_reference_error)


# ------------------------------------------------------------------ choosing the failure


def failure_origins(graph: CausalGraph) -> list[CausalNode]:
    """Failed steps no other failure leads to (the rest are victims), earliest first."""
    failed = [n for n in graph.failures() if n.kind == NodeKind.TASK]
    origins = [n for n in failed if not any(a.status == NodeStatus.FAILED for a in _data_ancestors(graph, n.id))]
    if not origins:  # no failed task: the deepest failed node that is not the request itself
        origins = [n for n in graph.failures() if n.kind != NodeKind.GOAL] or [n for n in graph.failures()]
    return sorted(origins, key=lambda n: (n.started_at is None, n.started_at or 0.0))


def _victim_to_origin(graph: CausalGraph, node: CausalNode) -> CausalNode:
    if node.status != NodeStatus.SKIPPED:
        return node
    bad = [
        a
        for a in _data_ancestors(graph, node.id)
        if a.status == NodeStatus.FAILED
        and not any(x.status == NodeStatus.FAILED for x in _data_ancestors(graph, a.id))
    ]
    return min(bad, key=lambda n: n.started_at or 0.0) if bad else node


# ------------------------------------------------------------------ diagnose


def diagnose(graph: CausalGraph, failure_id: str | None = None, *, annotate: bool = False) -> Diagnosis:
    """Explain one failure. `annotate=True` also adds a FAILED_BECAUSE edge (evidence `hypothesis`) to the graph."""
    also: list[str] = []
    skipped_note = ""
    if failure_id is None:
        origins = failure_origins(graph)
        if not origins:
            return Diagnosis(graph.trace_id, None, None, "unknown", [], [], True, "Nothing failed in this request.")
        failure, also = origins[0], [n.id for n in origins[1:]]
    else:
        found = graph.node(failure_id)
        if found is None:
            return Diagnosis(
                graph.trace_id, failure_id, None, "unknown", [], [], True, f"{failure_id} is not in this trace."
            )
        if found.status == NodeStatus.SKIPPED:
            skipped_note = f"{found.id} was skipped, so the cause is what it waited for. "
        failure = _victim_to_origin(graph, found)
    if failure.status not in (NodeStatus.FAILED, NodeStatus.SKIPPED):
        return Diagnosis(graph.trace_id, failure.id, None, "unknown", [], [], True, f"{failure.id} did not fail.")

    upstream = _data_ancestors(graph, failure.id)
    steps: list[tuple[CausalNode, int]] = [(failure, 0)] + [(a, i + 1) for i, a in enumerate(upstream)]
    candidates: list[tuple[Cause, int, float]] = []
    for node, d in steps:
        # A failed step is explained by what it recorded; a step that succeeded can only be abnormal by being instant.
        rules = FAILURE_RULES if node.status == NodeStatus.FAILED else (rule_instant_upstream,)
        for rule in rules:
            for cause in rule(graph, node):
                path = _verified_path(graph, node.id, failure.id)
                if path is None:
                    continue  # temporal only: never a cause
                cause.path = path
                candidates.append((cause, d, node.started_at or 0.0))

    # Abnormal steps with no verified path to the failure that merely happened earlier: temporal, never a cause.
    related = {n.id for n, _ in steps} | {n.id for n in _subtree(graph, failure.id)}
    temporal: list[Cause] = []
    for other in graph.nodes:
        if (
            other.id in related
            or other.kind != NodeKind.TASK
            or other.status != NodeStatus.FAILED
            or (other.started_at or 0.0) > (failure.started_at or 0.0)
        ):
            continue
        for cause in rule_error_text(graph, other):
            cause.strength = "temporal"
            cause.evidence.append(f"{other.id} has no verified link to {failure.id}; it only happened earlier")
            temporal.append(cause)

    attempts = _attempts(graph, failure)
    if not candidates and temporal:
        return Diagnosis(
            graph.trace_id,
            failure.id,
            None,
            "low",
            [f"{failure.id} failed with: {failure.error}"] if failure.error else [],
            temporal,
            False,
            skipped_note + "No verified cause. These earlier problems are not linked to it by any evidence.",
            also,
        )
    if not candidates:
        evidence = [f"{failure.id} failed with: {failure.error}"] if failure.error else []
        return Diagnosis(
            graph.trace_id,
            failure.id,
            None,
            "unknown",
            evidence,
            [],
            True,
            skipped_note
            + "The trace does not contain enough to say why this failed."
            + (f" It was tried {attempts} times." if attempts > 1 else ""),
            also,
        )

    rank = {"verified": 0, "circumstantial": 1}
    candidates.sort(key=lambda c: (rank[c[0].strength], -c[1], c[2]))  # strongest, then earliest (furthest upstream)
    best = candidates[0][0]
    top = [c for c, _, _ in candidates if c.strength == best.strength]
    competing = [c for c in top if c is not best and not _on_chain(graph, c, best)]
    if best.strength == "verified":
        confidence = "medium" if competing else "high"
    else:
        confidence = "medium"
    if attempts > 1:
        best.evidence.append(f"{failure.id} was tried {attempts} times and failed each time")
    alternatives = [c for c, _, _ in candidates if c is not best] + temporal
    summary = f"{skipped_note}{best.message}"
    if best.hint:
        summary += f" {best.hint}"
    diagnosis = Diagnosis(
        graph.trace_id, failure.id, best, confidence, list(best.evidence), alternatives, False, summary, also
    )
    if annotate and best.node_id != failure.id:
        graph.add_edge(CausalEdge(best.node_id, failure.id, EdgeType.FAILED_BECAUSE, Evidence.HYPOTHESIS))
    return diagnosis


def _on_chain(graph: CausalGraph, a: Cause, b: Cause) -> bool:
    """One leads to the other over verified edges (then the earlier explains the later, they do not compete)."""
    return a.node_id == b.node_id or bool(
        _verified_path(graph, a.node_id, b.node_id) or _verified_path(graph, b.node_id, a.node_id)
    )
