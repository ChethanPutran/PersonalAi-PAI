"""PAI's root-cause rules for the pai-causal analyzer (docs: src/pai/causal/README.md, Step 3).

The ranking, verified paths and confidence live in ``pai_causal.analyzer``; this module holds what only PAI knows:
  * ``MESSAGES``: code -> plain message and what to do, worded for PAI's app. The codes and wording mirror
    ``pai.plugins.operations.describe_failure`` (device_offline, device_timeout, permission_needed, incompatible_version,
    no_space) but are copied, not imported: the analysis stays free of the runtime.
  * the rules: the step's own error (``rule_error_text``), a step someone stopped (``rule_stopped``), what the router recorded when it found no target
    (``rule_router_rejections``), device state in the snapshot (``rule_device_state``), task-reference failures
    (``rule_reference_error``) and an upstream device step that finished in under 5 ms (``rule_instant_upstream``).
  * ``PAI_RULES`` (the set ``diagnose`` runs) and ``diagnose`` itself, wired with them.
"""

from __future__ import annotations

import re

from pai.causal.schema import (
    CANCELLED_FROM_OUTSIDE,
    CONFIRM_SPAN,
    CONFIRMATION_DENIED,
    PAI_SCHEMA,
    ROUTER_DECISION,
    TASK_CANCELLED,
)
from pai_causal.analyzer import (
    CIRCUMSTANTIAL_STRENGTH,
    VERIFIED_STRENGTH,
    Cause,
    Diagnosis,
    RuleSet,
    capability_of,
    device_of,
    error_text_rule,
    snapshot_of,
    subtree,
)
from pai_causal.analyzer import diagnose as diagnose_with
from pai_causal.analyzer import make_cause as engine_make_cause
from pai_causal.graph import CausalGraph
from pai_causal.models import CausalNode, NodeKind, NodeStatus

INSTANT_MS = 5.0  # a device task that "finished" faster did not really run
INSTANT_EXEMPT = ("chat.", "task.", "schedule.", "watch.", "transfer.status", "transfer.cancel", "llm_reason")
ONLINE_STATES = (None, "online", "connected")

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
    "approval_declined": (
        "PAI asked for your approval and you declined, so the step did not run.",
        "Nothing is broken: ask again and approve it if you do want it.",
    ),
    "stopped_at_approval": (
        "The step was still waiting for your approval when it was declined or stopped, so it did not run.",
        "Nothing is broken: ask again and approve it when PAI asks.",
    ),
    "stopped": (
        "The step was stopped before it finished; it did not fail by itself.",
        "Ask again if you still want it.",
    ),
    "request_ended": (
        "The whole request was stopped while this step was running; the step did not fail by itself.",
        "This happens when Stop is pressed, when the app or browser closes its connection, or when the server restarts. "
        "Ask again if you still want it.",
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


def _cause(code: str, node_id: str, rule: str, strength: str, evidence: list[str]) -> Cause:
    return engine_make_cause(code, node_id, rule, strength, evidence, MESSAGES)


def task_capability(node: CausalNode) -> str:
    """What a PAI task does (its capability id)."""
    return capability_of(node, PAI_SCHEMA)


# ------------------------------------------------------------------ anomaly rules (one small function each)

rule_error_text = error_text_rule(ERROR_PATTERNS, MESSAGES)


def rule_router_rejections(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """The router found no target: say why from what it recorded (decision.rejected), else that nothing offers it."""
    out: list[Cause] = []
    for d in [*subtree(graph, node.id), node]:
        if d.kind != NodeKind.DECISION or not d.name.startswith(ROUTER_DECISION):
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
                    VERIFIED_STRENGTH,
                    [
                        f"router.resolve for {task_capability(node)}: {r.get('plugin')} on {r.get('device')} left out: {reason}"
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
                    VERIFIED_STRENGTH,
                    [f"router.resolve for {task_capability(node)} found 0 candidates and recorded no rejection"],
                )
            )
    return out


def rule_stopped(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """The step was stopped, not broken: say whether it was still waiting for an approval, and why if it was recorded."""
    if node.kind != NodeKind.TASK or node.status != NodeStatus.FAILED:
        return []
    if (node.error or "").startswith(CANCELLED_FROM_OUTSIDE):
        # The step's coroutine was cancelled from above (nobody cancelled the task itself): the request ended.
        evidence = [f"{node.id} ({task_capability(node)}) was cancelled together with its request"]
        return [_cause("request_ended", node.id, "stopped", VERIFIED_STRENGTH, evidence)]
    if node.error != TASK_CANCELLED:
        return []
    below = subtree(graph, node.id)
    asked = next((n for n in below if n.name == CONFIRM_SPAN and n.attributes.get("outcome") == "cancelled"), None)
    reason = next((str(n.attributes["cancel_reason"]) for n in below if n.attributes.get("cancel_reason")), "")
    evidence = [f"{node.id} ({task_capability(node)}) ended with: {node.error}"]
    if reason:
        evidence.append(f"recorded reason: {reason}")
    if asked is None:
        return [_cause("stopped", node.id, "stopped", VERIFIED_STRENGTH, evidence)]
    waited = f" after {asked.duration_ms / 1000:.0f} s" if asked.duration_ms is not None else ""
    evidence.append(f"it was waiting for approval, which ended without one{waited}")
    code = "approval_declined" if reason == CONFIRMATION_DENIED else "stopped_at_approval"
    return [_cause(code, node.id, "stopped", VERIFIED_STRENGTH, evidence)]


def rule_device_state(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """Device state at planning time. Plausible, not proof: nothing recorded it as the reason, so circumstantial."""
    if node.kind != NodeKind.TASK or node.status != NodeStatus.FAILED:
        return []
    device_id = device_of(graph, node)
    snap = snapshot_of(graph)
    row = next((d for d in snap.get("devices") or [] if isinstance(d, dict) and d.get("id") == device_id), None)
    if not device_id or row is None:
        return []
    out: list[Cause] = []
    if row.get("status") not in ONLINE_STATES:
        out.append(
            _cause(
                "device_offline",
                node.id,
                "device_state",
                CIRCUMSTANTIAL_STRENGTH,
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
                CIRCUMSTANTIAL_STRENGTH,
                [
                    f"state.snapshot: remote use is off on {row.get('name') or device_id} and the request came from another device"
                ],
            )
        )
    return out


def rule_reference_error(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """A task reference (`$ref`) the scheduler could not resolve (planning/references.py records the code)."""
    code = node.attributes.get("reference_error")
    if not code:
        return []
    cause = _cause(
        "reference_failed",
        node.id,
        "reference_error",
        VERIFIED_STRENGTH,
        [f"{node.id} could not resolve a task reference: {code}"],
    )
    if code == "reference_needs_transfer":
        cause.hint = "Turn on orchestration.task_reference_file_staging, or run both steps on the same device."
    elif code == "reference_empty":
        cause.hint = "The earlier step returned an empty list: nothing was found (no plan or code fault)."
    return [cause]


def rule_instant_upstream(graph: CausalGraph, node: CausalNode) -> list[Cause]:
    """An OK step that took almost no time did not really run (test.md section 8). Circumstantial."""
    if node.kind != NodeKind.TASK or node.status != NodeStatus.OK or node.duration_ms is None:
        return []
    cap = task_capability(node)
    if node.duration_ms >= INSTANT_MS or cap.startswith(INSTANT_EXEMPT) or not _device_of_task(node):
        return []
    return [
        _cause(
            "nothing_ran",
            node.id,
            "instant_completion",
            CIRCUMSTANTIAL_STRENGTH,
            [f"{node.id} ({cap}) completed in {node.duration_ms:g} ms on a device: nothing probably ran"],
        )
    ]


def _device_of_task(node: CausalNode) -> bool:
    return bool(node.attributes.get("device_id") or (node.attributes.get("result") or {}).get("device_id"))


FAILURE_RULES = (rule_error_text, rule_stopped, rule_router_rejections, rule_device_state, rule_reference_error)
PAI_RULES = RuleSet(failure=FAILURE_RULES, upstream=(rule_instant_upstream,), temporal=(rule_error_text,))


def diagnose(graph: CausalGraph, failure_id: str | None = None, *, annotate: bool = False) -> Diagnosis:
    """Explain one failure of a PAI trace with PAI's rules. `annotate=True` also adds a FAILED_BECAUSE edge (evidence
    `hypothesis`) to the graph."""
    return diagnose_with(graph, failure_id, annotate=annotate, rules=PAI_RULES)
