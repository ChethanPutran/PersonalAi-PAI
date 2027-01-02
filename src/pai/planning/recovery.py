"""Replanning after a failure: when it is allowed, what the planner is shown, and how progress is checked.

Pure functions (no I/O, no model). The orchestrator uses them to decide whether to ask the planner for a replacement of
the part of a plan that failed, behind ``orchestration.replan_on_failure`` (default on). The rules are deliberately
narrow, because a failure must never become a way around a decision:

* Only a failure of the CALL itself is replanned: the input was wrong (``invalid_input``), something it needs is not
  there (``missing_dependency``), the result was not what the manifest promised (``verification_failed``) or the plan
  was wrong (``plan_error``). A permission denial, a transient glitch (the retry loop already handled it), a timeout
  whose outcome is unknown, a lost device and anything unclassified are NOT: no replan happens if ANY failed step is
  not in that set, so a denied step is never swapped for a different way of doing the same thing.
* A replan has a budget (``replan_max_attempts``), and a replacement that contains a step with the same capability and
  the same parameters as a step that already failed is refused: it would fail the same way.
* The planner sees the outputs of what worked and what failed as the same boundary-escaped DATA block staged planning
  uses; every replacement step still goes through normal authorization and the approval dialog.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pai.planning.models import TaskSpec
from pai.tasks.command_output import COMMAND_FAILED_CODE, without_start_failures
from pai.tasks.failure import FailureClass, classify_failure

REPLANNABLE = frozenset(
    {
        FailureClass.INVALID_INPUT,
        FailureClass.MISSING_DEPENDENCY,
        FailureClass.VERIFICATION_FAILED,
        FailureClass.PLAN_ERROR,
    }
)
COMMAND_CAPABILITY_ID = "shell.exec"
#: A program was refused something. That is a denial like any other: never worked around. The shell not being able to
#: START a program is not one (it says "Permission denied" for a folder): ``command_output.without_start_failures``.
_COMMAND_DENIED = re.compile(
    r"permission denied|not permitted|password is required|not in the sudoers|\bdenied\b", re.I
)
REPLAN_NOTE_CAPABILITY = "plan.replan"  # the note the reply sees (a result entry, not a runnable capability)


@dataclass(frozen=True)
class ReplanDecision:
    allowed: bool
    reason: str
    failed: list[dict[str, Any]] = field(default_factory=list)  # the failed tool steps (result entries)


def _is_chat(entry: Mapping[str, Any]) -> bool:
    return str(entry.get("capability") or "").startswith("chat.")


def failed_steps(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Result entries of tool steps that FAILED (a step skipped because a dependency failed is not itself a failure)."""
    out = []
    for r in result.get("results") or []:
        if not isinstance(r, Mapping) or _is_chat(r) or r.get("status") == "skipped":
            continue
        if r.get("success") is False or r.get("status") in ("failed", "cancelled"):
            out.append(dict(r))
    return out


def failure_class_of(entry: Mapping[str, Any]) -> FailureClass:
    """The class the task manager recorded on the result, else the same classification of its error text."""
    known = entry.get("failure_class")
    if known:
        try:
            return FailureClass(known)
        except ValueError:
            pass
    return classify_failure(str(entry.get("error") or "")).failure_class


def command_failed(entry: Mapping[str, Any]) -> bool:
    """An approved command that ran and ended with an error, without the system refusing it (a wrong path, a missing
    program). A command that was not allowed, or that timed out, is not one."""
    output = entry.get("output")
    if entry.get("capability") != COMMAND_CAPABILITY_ID or not isinstance(output, Mapping):
        return False
    if output.get("ok") is not False or output.get("error") != COMMAND_FAILED_CODE:
        return False
    refusals = without_start_failures(str(output.get("stderr") or ""))
    return not _COMMAND_DENIED.search(f"{refusals}\n{output.get('stdout') or ''}")


def replan_decision(result: Mapping[str, Any], *, replans_used: int, max_replans: int) -> ReplanDecision:
    """May the failed part of this run be replaced? See the module docstring for why the rule is narrow."""
    if replans_used >= max_replans:
        return ReplanDecision(False, f"the replan budget ({max_replans}) is used up")
    failed = failed_steps(result)
    if not failed:
        return ReplanDecision(False, "no step failed")
    for r in failed:
        cls = failure_class_of(r)
        if cls not in REPLANNABLE:
            who = r.get("spec_id") or r.get("task_id")
            return ReplanDecision(
                False, f"step {who} failed as {cls.value}: that is not fixed by a different plan", failed
            )
    return ReplanDecision(True, "every failed step failed because of its own call", failed)


def fingerprint(capability: str | None, parameters: Mapping[str, Any] | None) -> str:
    """Same capability + same parameters (a `$ref` counts as its own text) = the same call."""
    return f"{capability}|{json.dumps(parameters or {}, sort_keys=True, default=str)}"


def repeated_calls(new_tasks: Iterable[TaskSpec], failed_specs: Iterable[TaskSpec]) -> list[str]:
    """Ids of replacement steps that repeat a failed call exactly (the same capability with the same parameters)."""
    bad = {fingerprint(t.capability, t.parameters) for t in failed_specs}
    return [
        t.id
        for t in new_tasks
        if not (t.capability or "").startswith("chat.") and fingerprint(t.capability, t.parameters) in bad
    ]


MAX_REPEAT_REASKS = 1  # one more question after a repeated call, never a loop (ISS-0318)


def repeat_refused_note(repeated_ids: Iterable[str], new_tasks: Iterable[TaskSpec]) -> str:
    """One fact for the planner after it repeated a failed call: the call is not run again and what is left is a plain
    reply. Built from capability ids and step ids only (never parameters or failure text), so it carries nothing an
    outsider wrote. It is appended to the stage digest, which the prompt already presents as DATA."""
    wanted = set(repeated_ids)
    caps = sorted({str(t.capability) for t in new_tasks if t.id in wanted})
    return (
        f"- SYSTEM NOTE: your replacement planned {', '.join(caps) or 'a call'} with the same parameters as a step that "
        "already failed. The system never runs a repeated call. Nothing in the failures above names a value to change, "
        "so plan ONLY the plain reply that says what failed."
    )


def carried_after_failure(result: Mapping[str, Any], failed: list[dict[str, Any]]) -> dict[str, Any]:
    """What the replacement run carries so the final reply can speak about ALL of it: the steps that worked (their
    results) plus one note saying which steps were replaced and why. The failed results themselves are not carried:
    they were replaced, so they must not make the final outcome 'failed'."""
    failed_ids = {f.get("spec_id") or f.get("task_id") for f in failed}
    worked = [
        dict(r)
        for r in result.get("results") or []
        if isinstance(r, Mapping)
        and not _is_chat(r)
        and r.get("status") != "skipped"
        and r.get("success") is not False
        and (r.get("spec_id") or r.get("task_id")) not in failed_ids
    ]
    note = {
        "task_id": "replan",
        "status": "completed",
        "capability": REPLAN_NOTE_CAPABILITY,
        "success": True,
        "output": {
            "replaced_steps": sorted(str(i) for i in failed_ids),
            "why": [f"{f.get('spec_id') or f.get('task_id')}: {str(f.get('error') or '')[:160]}" for f in failed],
        },
    }
    return {
        "results": [*worked, note],
        "completed": [str(r.get("spec_id") or r.get("task_id")) for r in worked],
        "failed": [],
    }


REPLAN_STAGE_BASE = 100
REPLAN_KIND = "replan"  # of a stored plan that replaces what failed


def replan_stage(stage: int, n: int) -> int:
    """The stage number the n-th replacement of a plan's stage ``stage`` runs under. It keys the runtime tasks
    (``<request>:s<N>:<step>``) and the plan record, so it must not collide with the next staged-planning stage
    (1, 2, 3...): replacements are numbered ``100*n + stage`` (101, 102, 201...)."""
    return REPLAN_STAGE_BASE * n + max(1, stage)


def _rename_refs(value: Any, mapping: Mapping[str, str]) -> Any:
    if isinstance(value, dict):
        if set(value) == {"$ref"} and isinstance(value["$ref"], dict) and value["$ref"].get("task") in mapping:
            return {"$ref": {**value["$ref"], "task": mapping[value["$ref"]["task"]]}}
        return {k: _rename_refs(v, mapping) for k, v in value.items()}
    if isinstance(value, list):
        return [_rename_refs(v, mapping) for v in value]
    return value


def rename_tasks(tasks: list[TaskSpec], prefix: str) -> list[TaskSpec]:
    """The replacement plan numbers its steps task_1.. again; prefix every id (``r1_task_1``) and rewrite ``depends_on``,
    every ``$ref`` and every ``foreach`` source that names one of them, so results of the two plans can never be confused."""
    import dataclasses

    mapping = {t.id: f"{prefix}{t.id}" for t in tasks}
    return [
        dataclasses.replace(
            t,
            id=mapping[t.id],
            depends_on=[mapping.get(d, d) for d in t.depends_on],
            parameters=_rename_refs(t.parameters or {}, mapping),
            foreach=(
                t.foreach.model_copy(update={"task": mapping.get(t.foreach.task, t.foreach.task)})
                if t.foreach is not None
                else None
            ),
        )
        for t in tasks
    ]
