"""Root-cause analyzer: deterministic, no model, stdlib only.

    diagnosis = diagnose(graph)                 # the failure nearest the root
    diagnosis = diagnose(graph, "task:t3")      # a specific one (a skipped task is explained by what it waited for)
    diagnosis = diagnose(graph, rules=MY_RULES) # an application's own anomaly rules

How it decides, in order:
  1. Pick the failure. None given = the failed tasks that no other failure leads to (their own failures, not victims).
  2. Collect candidate causes from small anomaly rules (``RuleSet.failure`` on the failure and every failed ancestor over
     DEPENDS_ON / CONSUMED edges; ``RuleSet.upstream`` on ancestors that succeeded, e.g. "finished suspiciously fast").
  3. Rank: verified before circumstantial, then the earliest (furthest upstream), then by time.
     A candidate whose node has no VERIFIED path to the failure is only temporal, and is never reported as a cause.
  4. Confidence:
       high    one verified candidate (or a chain of them: the earliest explains the rest)
       medium  competing verified candidates on branches that do not lead to each other, or a single circumstantial one
       low     the cause is only temporal (no verified path; found by ``RuleSet.temporal`` on unrelated earlier failures)
       unknown nothing in the evidence explains the failure; `root_cause` is None and the raw error is the evidence
Strength: `verified` = recorded by the component that made the decision, or the failing step's own error text;
`circumstantial` = state that makes it plausible but nothing recorded it as the reason. It never reports a cause the
evidence does not contain.

A rule is ``(graph, node) -> list[Cause]``. ``DEFAULT_RULES`` maps the failing step's own error text to a code
(``error_text_rule``); an application adds rules that read its own decision and state records.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from pai_causal.graph import CausalGraph
from pai_causal.models import CausalEdge, CausalNode, EdgeType, Evidence, NodeKind, NodeStatus
from pai_causal.schema import TraceSchema

DATA_EDGES = (EdgeType.DEPENDS_ON, EdgeType.CONSUMED)
VERIFIED = (Evidence.VERIFIED_DEPENDENCY, Evidence.VERIFIED_CAUSAL)
VERIFIED_STRENGTH = "verified"
CIRCUMSTANTIAL_STRENGTH = "circumstantial"
TEMPORAL_STRENGTH = "temporal"
_STRENGTH_RANK = {VERIFIED_STRENGTH: 0, CIRCUMSTANTIAL_STRENGTH: 1}

#: code -> (plain message, what to do)
Messages = Mapping[str, tuple[str, str]]
FALLBACK_MESSAGE = ("The step failed.", "")

DEFAULT_MESSAGES: dict[str, tuple[str, str]] = {
    "permission_needed": (
        "A permission the step needed was not granted.",
        "Grant the permission, then try again.",
    ),
    "file_access_denied": ("Access to a file or folder was refused.", "Allow access to that path, then try again."),
    "device_offline": ("The machine that had to run the step could not be reached.", "Bring it online and try again."),
    "device_timeout": ("The step took too long to finish.", "Check the network connection and try again."),
    "no_space": ("The machine ran out of storage.", "Free some space and try again."),
    "declined": ("The step needed an approval that was declined or timed out.", "Approve it when asked, or ask again."),
    "incompatible_version": ("A component's version cannot run there.", "Update it, or use a compatible version."),
}

DEFAULT_ERROR_PATTERNS: list[tuple[re.Pattern[str], str]] = [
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


@dataclass
class Cause:
    """One candidate cause of a failure."""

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
        """JSON-ready."""
        return asdict(self)


@dataclass
class Diagnosis:
    """The analyzer's answer for one failure."""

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
        """JSON-ready."""
        return asdict(self)


def make_cause(
    code: str, node_id: str, rule: str, strength: str, evidence: list[str], messages: Messages = DEFAULT_MESSAGES
) -> Cause:
    """A Cause whose message and hint come from `messages` (an unknown code gets a plain "The step failed.")."""
    message, hint = messages.get(code, FALLBACK_MESSAGE)
    return Cause(
        code=code, message=message, hint=hint, node_id=node_id, rule=rule, strength=strength, evidence=evidence
    )


# ------------------------------------------------------------------ graph helpers (also for application rules)


def data_ancestors(graph: CausalGraph, node_id: str) -> list[CausalNode]:
    """Upstream nodes over data edges (DEPENDS_ON, CONSUMED), nearest first."""
    return graph.ancestors(node_id, DATA_EDGES)


def verified_path(graph: CausalGraph, source: str, target: str) -> list[str] | None:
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


def snapshot_of(graph: CausalGraph) -> dict[str, Any]:
    """The recorded state snapshot (the first STATE node's state attribute); {} when the trace has none."""
    key = graph.schema.state_attribute
    for n in graph.nodes:
        if n.kind == NodeKind.STATE and isinstance(n.attributes.get(key), dict):
            snap: dict[str, Any] = n.attributes[key]
            return snap
    return {}


def subtree(graph: CausalGraph, node_id: str) -> list[CausalNode]:
    """Everything a node started or produced (TRIGGERED / PRODUCED descendants)."""
    return graph.descendants(node_id, (EdgeType.TRIGGERED, EdgeType.PRODUCED))


def capability_of(node: CausalNode, schema: TraceSchema) -> str:
    """What a task does: its capability attribute, else its planned spec's, else the span name after ':'."""
    spec = node.attributes.get(schema.spec_attribute)
    return str(
        node.attributes.get(schema.capability_attribute)
        or (spec.get(schema.spec_capability_key) if isinstance(spec, dict) else None)
        or node.name.split(":", 1)[-1]
    )


def device_of(graph: CausalGraph, node: CausalNode) -> str | None:
    """Where a node ran: the device attribute on it or on the first span under it that has one."""
    key = graph.schema.device_attribute
    for n in [node, *subtree(graph, node.id)]:
        if n.attributes.get(key):
            return str(n.attributes[key])
    return None


def attempts_of(graph: CausalGraph, node: CausalNode) -> int:
    """How many times the task behind a node ran (`task:<id>`, `task:<id>#2` ...)."""
    base = node.id.split("#", 1)[0]
    return sum(1 for n in graph.nodes if n.id == base or n.id.startswith(base + "#"))


# ------------------------------------------------------------------ rules
Rule = Callable[[CausalGraph, CausalNode], list[Cause]]


def error_text_rule(
    patterns: Sequence[tuple[re.Pattern[str], str]] = DEFAULT_ERROR_PATTERNS,
    messages: Messages = DEFAULT_MESSAGES,
    name: str = "error_text",
) -> Rule:
    """A rule mapping a failed step's own error text to a code (first matching pattern wins). Skipped steps carry a
    derived message, not an error of their own, so they never match."""

    def rule(graph: CausalGraph, node: CausalNode) -> list[Cause]:
        if node.status != NodeStatus.FAILED or not node.error:
            return []
        for pattern, code in patterns:
            if pattern.search(node.error):
                return [
                    make_cause(
                        code, node.id, name, VERIFIED_STRENGTH, [f"{node.id} failed with: {node.error}"], messages
                    )
                ]
        return []

    rule.__name__ = f"rule_{name}"
    return rule


rule_error_text = error_text_rule()


@dataclass(frozen=True)
class RuleSet:
    """Which rules the analyzer runs where.

    ``failure``: on the failure and its failed data ancestors. ``upstream``: on data ancestors that succeeded (a step can
    only be abnormal by how it succeeded, e.g. instantly). ``temporal``: on failed tasks with no verified link to the
    failure that happened earlier (their causes are listed as temporal alternatives, never as the root cause).
    """

    failure: tuple[Rule, ...]
    upstream: tuple[Rule, ...] = ()
    temporal: tuple[Rule, ...] = ()


DEFAULT_RULES = RuleSet(failure=(rule_error_text,), temporal=(rule_error_text,))


# ------------------------------------------------------------------ choosing the failure


def failure_origins(graph: CausalGraph) -> list[CausalNode]:
    """Failed steps no other failure leads to (the rest are victims), earliest first."""
    failed = [n for n in graph.failures() if n.kind == NodeKind.TASK]
    origins = [n for n in failed if not any(a.status == NodeStatus.FAILED for a in data_ancestors(graph, n.id))]
    if not origins:  # no failed task: the deepest failed node that is not the request itself
        origins = [n for n in graph.failures() if n.kind != NodeKind.GOAL] or [n for n in graph.failures()]
    return sorted(origins, key=lambda n: (n.started_at is None, n.started_at or 0.0))


def _victim_to_origin(graph: CausalGraph, node: CausalNode) -> CausalNode:
    if node.status != NodeStatus.SKIPPED:
        return node
    bad = [
        a
        for a in data_ancestors(graph, node.id)
        if a.status == NodeStatus.FAILED and not any(x.status == NodeStatus.FAILED for x in data_ancestors(graph, a.id))
    ]
    return min(bad, key=lambda n: n.started_at or 0.0) if bad else node


# ------------------------------------------------------------------ diagnose


def diagnose(
    graph: CausalGraph, failure_id: str | None = None, *, annotate: bool = False, rules: RuleSet = DEFAULT_RULES
) -> Diagnosis:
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

    upstream = data_ancestors(graph, failure.id)
    steps: list[tuple[CausalNode, int]] = [(failure, 0)] + [(a, i + 1) for i, a in enumerate(upstream)]
    candidates: list[tuple[Cause, int, float]] = []
    for node, d in steps:
        # A failed step is explained by what it recorded; a step that succeeded can only be abnormal by how it did.
        for rule in rules.failure if node.status == NodeStatus.FAILED else rules.upstream:
            for cause in rule(graph, node):
                path = verified_path(graph, node.id, failure.id)
                if path is None:
                    continue  # temporal only: never a cause
                cause.path = path
                candidates.append((cause, d, node.started_at or 0.0))

    # Abnormal steps with no verified path to the failure that merely happened earlier: temporal, never a cause.
    related = {n.id for n, _ in steps} | {n.id for n in subtree(graph, failure.id)}
    temporal: list[Cause] = []
    for other in graph.nodes:
        if (
            other.id in related
            or other.kind != NodeKind.TASK
            or other.status != NodeStatus.FAILED
            or (other.started_at or 0.0) > (failure.started_at or 0.0)
        ):
            continue
        for rule in rules.temporal:
            for cause in rule(graph, other):
                cause.strength = TEMPORAL_STRENGTH
                cause.evidence.append(f"{other.id} has no verified link to {failure.id}; it only happened earlier")
                temporal.append(cause)

    attempts = attempts_of(graph, failure)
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

    # strongest, then earliest (furthest upstream), then by time
    candidates.sort(key=lambda c: (_STRENGTH_RANK.get(c[0].strength, len(_STRENGTH_RANK)), -c[1], c[2]))
    best = candidates[0][0]
    top = [c for c, _, _ in candidates if c.strength == best.strength]
    competing = [c for c in top if c is not best and not _on_chain(graph, c, best)]
    if best.strength == VERIFIED_STRENGTH:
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
        verified_path(graph, a.node_id, b.node_id) or verified_path(graph, b.node_id, a.node_id)
    )
