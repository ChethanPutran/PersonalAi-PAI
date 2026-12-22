"""Replay and counterfactual probes on the ROUTER's recorded decisions (Step 5; stdlib only, offline, read-only).

What it does: take a `router.resolve` decision as recorded in the trace (ranked candidates + every device/plugin pair that
was left out with the reason) and re-evaluate it against a modified copy of that recorded state: "would a target have been
found if the permission were granted / the device online / the plugin installed?". If the outcome flips from "no target"
to "routed", and that left-out pair was the diagnosed cause, the FAILED_BECAUSE edge is upgraded from `hypothesis` to
`verified_causal`. A probe that changes nothing leaves the edge a hypothesis.

What it never does: run a capability, call a model, open a connection, read the user's data or write memory. Routing
decisions are plain recorded data, so replaying them cannot have side effects; capabilities with side effects (shell, files
write, transfers, input control, schedules ...) are only ever described (`described_only`), never executed or simulated.
Planning replay (re-running the planner on the recorded prompt) is NOT done: a model call is neither free nor deterministic,
and the planner's capability catalog is not yet recorded (see TODO, Step 5).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from pai.causal.schema import ROUTER_DECISION
from pai_causal.analyzer import Cause, Diagnosis
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalEdge, CausalNode, EdgeType, Evidence, NodeKind

#: A recorded candidate count above this is not compared with the listed candidates (the record is cut off).
MAX_LISTED_CANDIDATES = 10
_PROBE_PARTS_MIN = 2  # kind:device
_PROBE_PARTS_MAX = 3  # kind:device:plugin

#: Capabilities a replay must only describe (they act on the world), by prefix. Probing the router for them is still
#: pure data, but nothing about them is ever executed.
SIDE_EFFECT_PREFIXES = (
    "shell.",
    "files.write",
    "files.delete",
    "files.move",
    "files.copy",
    "files.mkdir",
    "files.archive",
    "files.extract",
    "process.kill",
    "docker.start",
    "docker.stop",
    "docker.restart",
    "transfer.",
    "input.",
    "keyboard.",
    "computer.",
    "schedule.",
    "watch.",
    "agent.",
    "notification.",
    "camera.",
    "screen.",
)

KINDS = {
    "grant_permission": re.compile(r"permission not allowed", re.I),
    "device_online": re.compile(r"device offline", re.I),
    "install_plugin": re.compile(r"not installed", re.I),
}
CODE_TO_KIND = {
    "permission_needed": "grant_permission",
    "device_offline": "device_online",
    "plugin_not_installed": "install_plugin",
}


@dataclass(frozen=True)
class Probe:
    """A change to the recorded state. `plugin` None = every plugin on that device."""

    kind: str
    device: str
    plugin: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown probe {self.kind!r} (use one of {sorted(KINDS)})")

    @staticmethod
    def parse(text: str) -> Probe:
        """`kind:device[:plugin]`, the form the admin API takes."""
        parts = text.split(":")
        if len(parts) not in (_PROBE_PARTS_MIN, _PROBE_PARTS_MAX) or not all(parts):
            raise ValueError("a probe looks like kind:device or kind:device:plugin")
        return Probe(parts[0], parts[1], parts[2] if len(parts) == _PROBE_PARTS_MAX else None)


@dataclass
class Outcome:
    routed: bool
    device: str | None
    candidates: list[dict[str, Any]]

    def describe(self) -> str:
        return f"routed to {self.device}" if self.routed else "no target found"


@dataclass
class Counterfactual:
    node_id: str
    capability: str
    probe: Probe
    before: Outcome
    after: Outcome
    flipped: bool
    note: str
    described_only: bool = False  # a capability with side effects: only described, never executed

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Difference:
    node_id: str
    what: str


@dataclass
class ReplayReport:
    trace_id: str
    differences: list[Difference] = field(default_factory=list)  # where the replay differs from the recorded run
    counterfactuals: list[Counterfactual] = field(default_factory=list)
    verification: Verification | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Verification:
    verified: bool
    note: str
    probe: Probe | None = None


# ------------------------------------------------------------------ pure routing re-evaluation


def _decisions(graph: CausalGraph) -> list[CausalNode]:
    return [
        n
        for n in graph.nodes
        if n.kind == NodeKind.DECISION
        and n.name.startswith(ROUTER_DECISION)
        and isinstance(n.attributes.get("decision"), dict)
    ]


def _outcome(candidates: list[dict[str, Any]], preferred: str | None) -> Outcome:
    ranked = sorted(enumerate(candidates), key=lambda ic: (0 if ic[1].get("device_id") == preferred else 1, ic[0]))
    ordered = [c for _, c in ranked]
    return Outcome(bool(ordered), ordered[0].get("device_id") if ordered else None, ordered)


def baseline(node: CausalNode) -> Outcome:
    dec = node.attributes["decision"]
    return _outcome(
        [dict(c) for c in dec.get("candidates") or [] if isinstance(c, dict)], dec.get("preferred_device_id")
    )


def apply_probes(node: CausalNode, probes: Sequence[Probe]) -> Outcome:
    """The recorded candidates plus every recorded rejection that a probe lifts (marked hypothetical)."""
    dec = node.attributes["decision"]
    candidates = [dict(c) for c in dec.get("candidates") or [] if isinstance(c, dict)]
    for r in dec.get("rejected") or []:
        if not isinstance(r, dict):
            continue
        reason = str(r.get("reason") or "")
        for p in probes:
            if (
                KINDS[p.kind].search(reason)
                and str(r.get("device")) == p.device
                and (p.plugin is None or str(r.get("plugin")) == p.plugin)
            ):
                candidates.append({"device_id": r.get("device"), "plugin_id": r.get("plugin"), "hypothetical": True})
                break
    return _outcome(candidates, dec.get("preferred_device_id"))


def _side_effects(capability: str) -> bool:
    return capability.startswith(SIDE_EFFECT_PREFIXES)


# ------------------------------------------------------------------ replay and probes


def replay_routing(graph: CausalGraph) -> list[Difference]:
    """Re-derive every recorded routing outcome from its own decision record and say where it disagrees with the run."""
    out: list[Difference] = []
    for n in _decisions(graph):
        recorded = n.attributes.get("candidate_count")
        got = baseline(n)
        shown = len(n.attributes["decision"].get("candidates") or [])
        if isinstance(recorded, int) and recorded <= MAX_LISTED_CANDIDATES and recorded != shown:
            out.append(Difference(n.id, f"the run found {recorded} target(s) but the decision record lists {shown}"))
        if isinstance(recorded, int) and (recorded > 0) != got.routed:
            out.append(
                Difference(
                    n.id,
                    f"the run {'routed' if recorded else 'found no target'} but the replay "
                    f"{'routed' if got.routed else 'finds no target'}",
                )
            )
    return out


def probe_routing(graph: CausalGraph, probes: Sequence[Probe]) -> list[Counterfactual]:
    """For every recorded routing decision, what would each probe have changed? Pure data: nothing is executed."""
    out: list[Counterfactual] = []
    for n in _decisions(graph):
        cap = str(n.attributes.get("capability") or "?")
        before = baseline(n)
        for p in probes:
            after = apply_probes(n, [p])
            flipped = before.routed != after.routed
            if flipped:
                note = (
                    f"with {p.kind.replace('_', ' ')} on {p.device}"
                    + (f"/{p.plugin}" if p.plugin else "")
                    + f", the router would have found a target ({after.device})"
                )
            elif after.candidates != before.candidates:
                note = "it would have had more candidates, but the outcome is the same"
            else:
                note = "nothing recorded in the decision is affected by this change"
            out.append(Counterfactual(n.id, cap, p, before, after, flipped, note, described_only=_side_effects(cap)))
    return out


def verify_cause(graph: CausalGraph, diagnosis: Diagnosis) -> Verification:
    """Try to confirm a router-based diagnosis by lifting exactly the rejection it blames. Flip = the edge becomes
    `verified_causal` (it is created if the graph has no FAILED_BECAUSE edge yet); no flip = it stays a hypothesis."""
    cause: Cause | None = diagnosis.root_cause
    if cause is None or cause.rule != "router_rejection":
        return Verification(False, "only causes found in the router's recorded decision can be replayed")
    kind = CODE_TO_KIND.get(cause.code)
    facts = cause.facts or {}
    if kind is None or not facts.get("device"):
        return Verification(False, f"{cause.code} cannot be tested by changing one thing in the router's state")
    probe = Probe(kind, facts["device"], facts.get("plugin"))
    node = graph.node(cause.node_id)
    if node is None or "decision" not in node.attributes:
        return Verification(False, "the router's decision record is missing", probe)
    before, after = baseline(node), apply_probes(node, [probe])
    if before.routed or not after.routed:
        return Verification(
            False, "changing it would not have changed the outcome (other things also blocked the router)", probe
        )
    target = diagnosis.failure_id
    if target and graph.node(target) is not None:
        existing = next(
            (
                e
                for e in graph.edges
                if e.type == EdgeType.FAILED_BECAUSE and e.source == cause.node_id and e.target == target
            ),
            None,
        )
        if existing is not None:
            existing.evidence = Evidence.VERIFIED_CAUSAL
        else:
            graph.add_edge(CausalEdge(cause.node_id, target, EdgeType.FAILED_BECAUSE, Evidence.VERIFIED_CAUSAL))
    diagnosis.evidence.append(
        f"replay: with that change the router would have found a target ({after.device}); verified"
    )
    return Verification(True, "the outcome flips when only this is changed", probe)


def run_replay(graph: CausalGraph, diagnosis: Diagnosis, probes: Sequence[Probe] = ()) -> ReplayReport:
    return ReplayReport(
        trace_id=graph.trace_id,
        differences=replay_routing(graph),
        counterfactuals=probe_routing(graph, probes),
        verification=verify_cause(graph, diagnosis),
    )
