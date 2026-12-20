"""Plan pitfalls: what the planner got wrong before for a kind of goal, as a closed set of codes.

When a plan needed a correction and the corrected plan then ran successfully, the kind of mistake is remembered with the
goal's procedure (`ProceduralMemory`), and the next planning call for a similar goal is warned about it. Only a CODE from
the closed `Pitfall` set is stored, never the checker's message, the model's text or anything the user wrote: the hint a
planner reads is the fixed text below. Pure module (no I/O, no model); written through `MemoryManager.remember_procedure`
like every memory write.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum


class Pitfall(StrEnum):
    BROKEN_JSON = "broken_json"
    FILE_PARAMETER = "file_parameter"
    UNKNOWN_CAPABILITY = "unknown_capability"
    REFERENCE_NOT_ALLOWED = "reference_not_allowed"
    WRONG_DEVICE = "wrong_device"
    MISSING_DEPENDENCY = "missing_dependency"
    MISSING_STEP = "missing_step"
    # What a REPLAN had to repair (orchestrator.replan_on_failure): a step failed because of its own call.
    STEP_BAD_INPUT = "step_bad_input"
    STEP_NEEDED_MISSING = "step_needed_missing"
    STEP_RESULT_CHECK = "step_result_check"


#: What the planner is told (fixed system text; nothing here ever comes from a user, a tool or a model).
HINTS = {
    Pitfall.BROKEN_JSON: 'an earlier plan for a goal like this was not valid JSON; keep every {"$ref": ...} as a whole parameter value, never inside a string',
    Pitfall.FILE_PARAMETER: "an earlier plan for a goal like this put text or a listing into a parameter that names a file; use a written path or a file from a producer step",
    Pitfall.UNKNOWN_CAPABILITY: "an earlier plan for a goal like this used a capability that does not exist; use only the capability ids listed",
    Pitfall.REFERENCE_NOT_ALLOWED: "an earlier plan for a goal like this passed another task's result where only a written value is allowed (shell, transfers, devices)",
    Pitfall.WRONG_DEVICE: "an earlier plan for a goal like this chose a device that is offline or cannot do the step; use the devices listed",
    Pitfall.MISSING_DEPENDENCY: "an earlier plan for a goal like this depended on a step that was not in the plan; check every depends_on id",
    Pitfall.MISSING_STEP: "an earlier plan for a goal like this left out a step the goal asks for (for example saving a file); cover every part of the goal",
    Pitfall.STEP_BAD_INPUT: "an earlier plan for a goal like this gave a step a value its capability rejected; check every parameter against the capability's parameters and the real results of earlier steps",
    Pitfall.STEP_NEEDED_MISSING: "an earlier plan for a goal like this had a step that needed a file, program or earlier result that was not there; look first (list or search) before reading or using it",
    Pitfall.STEP_RESULT_CHECK: "an earlier plan for a goal like this had a step whose result failed its checks (for example empty); make sure its input exists and is what the step expects",
}

# (substring of a system-written checker message, code). The messages are written by PlanVerifier / GoalDecomposer.
_RULES = (
    ("not valid JSON", Pitfall.BROKEN_JSON),
    ("names a file, so it takes", Pitfall.FILE_PARAMETER),
    ("does not take a file", Pitfall.FILE_PARAMETER),
    ("which is not available for this user", Pitfall.UNKNOWN_CAPABILITY),
    ("unknown capability", Pitfall.UNKNOWN_CAPABILITY),
    ("cannot take values from another task", Pitfall.REFERENCE_NOT_ALLOWED),
    ("must be written in the plan", Pitfall.REFERENCE_NOT_ALLOWED),
    ("task references are not enabled", Pitfall.REFERENCE_NOT_ALLOWED),
    ("no online device named", Pitfall.WRONG_DEVICE),
    ("does not offer", Pitfall.WRONG_DEVICE),
    ("depends on unknown task", Pitfall.MISSING_DEPENDENCY),
    ("writes a file", Pitfall.MISSING_STEP),
    ("no step searches there", Pitfall.MISSING_STEP),
    ("copies a file inside ONE device", Pitfall.MISSING_STEP),
)
MAX_PITFALLS = 5

# What a failed-then-repaired step teaches, by the failure class the task manager recorded (pai.tasks.failure). Only the
# classes a replan repairs have a lesson; a permission denial, a timeout or a lost device says nothing about the plan.
_FROM_FAILURE = {
    "invalid_input": Pitfall.STEP_BAD_INPUT,
    "missing_dependency": Pitfall.STEP_NEEDED_MISSING,
    "verification_failed": Pitfall.STEP_RESULT_CHECK,
}


def from_failure_classes(classes: Iterable[str]) -> list[Pitfall]:
    """The pitfall codes for the failure classes of steps a replan repaired (each once, in order; others ignored)."""
    found: list[Pitfall] = []
    for c in classes:
        code = _FROM_FAILURE.get(str(c))
        if code is not None and code not in found:
            found.append(code)
    return found


def classify(issues: Iterable[str]) -> list[Pitfall]:
    """The pitfall codes for some checker messages (unrecognised messages are ignored), each once, in order."""
    found: list[Pitfall] = []
    for issue in issues:
        low = str(issue)
        for needle, code in _RULES:
            if needle in low and code not in found:
                found.append(code)
    return found


def hints(codes: Iterable[str]) -> list[str]:
    """The fixed hint text for stored codes (an unknown or tampered code is skipped)."""
    out: list[str] = []
    for c in codes:
        try:
            out.append(HINTS[Pitfall(c)])
        except (ValueError, KeyError):
            continue
    return out[:MAX_PITFALLS]
