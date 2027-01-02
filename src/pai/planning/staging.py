"""Staged planning: plan only what can be known now, run it, then plan the rest from the real results.

Some goals cannot be planned in one go ("open the 3 largest log files": which files? only listing them tells). With
`orchestrator.staged_planning` on, the planner may end a plan with the `plan.continue` step instead of guessing. After
that stage ran, the orchestrator plans again; the second planner call sees what the first stage produced as a bounded,
boundary-wrapped DATA block (`stage_results`), never as instructions. Pure functions here, no I/O and no model.

Safety: the second stage's values reach the planner through MODEL TEXT, which `$ref` taint tracking cannot follow. So
when any first-stage output may hold text an outsider wrote (everything not on `taint.TRUSTED_OUTPUT_*`), EVERY task of
the next stage is marked tainted: none can use a remembered approval or a pre-approval, each asks again, once-only.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from pai.planning.models import TaskSpec
from pai.planning.stage_refs import stage_label
from pai.planning.taint import TAINTED_INPUTS_KEY, output_untrusted

CONTINUE_CAPABILITY_ID = "plan.continue"
#: Set on the reply-only plan that stands in for a stage that could not be planned: the request is then unfinished.
STAGE_NOT_PLANNED_KEY = "stage_not_planned"
#: Planning-context key the orchestrator sets from the request's strategy: may the planner offer `plan.continue`?
OFFER_CONTINUE_CONTEXT_KEY = "offer_plan_continue"
#: Planning-context keys of the hierarchical strategy (PAI-ORCH-031): the goal of the ONE outline step being planned
#: (present = an expansion: no reply task, capability retrieval and the coverage checks look at this step), and the most
#: tasks it may have. The outline and the step's inputs arrive as the ordinary ``stage_results`` data block.
EXPAND_CONTEXT_KEY = "expand_step"
EXPAND_MAX_TASKS_CONTEXT_KEY = "expand_max_tasks"
STAGE_TAINT_PARAM = "stage_results"  # the name recorded in `tainted_inputs` for a task planned from stage results

MAX_ENTRY_CHARS = 1200  # one task's output in the digest
MAX_DIGEST_CHARS = 6000  # the whole digest
MAX_ENTRIES = 20


DEFAULT_MAX_STAGES = 2


def has_continue(tasks: Iterable[Any]) -> bool:
    """True when a plan ends by asking to be continued."""
    return any(getattr(t, "capability", None) == CONTINUE_CAPABILITY_ID for t in tasks)


def continue_offered(context: Mapping[str, Any], default: bool) -> bool:
    """May this planner call offer `plan.continue`? The request's strategy says so in the context
    (`OFFER_CONTINUE_CONTEXT_KEY`); without it (a direct caller) ``default`` (the decomposer's own flag) decides. Never in
    the last allowed stage: a stage left over is what makes another stage possible."""
    stated = context.get(OFFER_CONTINUE_CONTEXT_KEY)
    offered = default if stated is None else bool(stated)
    return offered and int(context.get("stage") or 1) < int(context.get("max_stages") or DEFAULT_MAX_STAGES)


def should_continue(tasks: Iterable[Any], result: Mapping[str, Any], *, stage: int, max_stages: int) -> bool:
    """Plan again only when the stage asked for it, everything in it succeeded, and the stage budget allows."""
    return (
        stage < max_stages and result.get("status") == "completed" and not result.get("failed") and has_continue(tasks)
    )


def _entries(results: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [
        r
        for r in results
        if isinstance(r, Mapping)
        and r.get("capability") != CONTINUE_CAPABILITY_ID
        and not str(r.get("capability") or "").startswith("chat.")
    ]


MAX_CALL_CHARS = 300  # the call a failed step made, in the digest


def _tried(spec: TaskSpec | None) -> str:
    """The call a failed step made ("tried files.read {...}"), so a replacement can change something instead of
    repeating it (ISS-0318: a vague failure text gave the planner nothing to change). References stay as written."""
    if spec is None:
        return ""
    text = json.dumps(spec.parameters or {}, sort_keys=True, default=str, ensure_ascii=False)
    return f"; the call was {spec.capability} {text[:MAX_CALL_CHARS]}{'…' if len(text) > MAX_CALL_CHARS else ''}"


MAX_PRINTED_CHARS = 400  # what a failed command printed, in the digest


def _printed(output: Any) -> str:
    """The end of what a failed command printed: the reason is there, not in "exited with code 1"."""
    if not isinstance(output, Mapping):
        return ""
    text = " ".join(str(output.get("stderr") or output.get("stdout") or "").split())
    if not text:
        return ""
    return f"; it printed: {'…' if len(text) > MAX_PRINTED_CHARS else ''}{text[-MAX_PRINTED_CHARS:]}"


def stage_digest(results: Iterable[Mapping[str, Any]], specs: Iterable[TaskSpec] | None = None) -> str:
    """What the finished stage produced, as plain bounded text (one block per task). Untrusted DATA.

    ``specs``: the steps that ran; a failed step then also shows the call it made (capability and parameters)."""
    by_id = {t.id: t for t in specs or []}
    lines: list[str] = []
    for r in _entries(results)[:MAX_ENTRIES]:
        who = f"{stage_label(r) or r.get('spec_id') or r.get('task_id')} ({r.get('capability') or '?'})"
        if r.get("success") is False or r.get("status") in ("failed", "skipped", "cancelled"):
            kind = f" ({r['failure_class']})" if r.get("failure_class") else ""  # what kind of failure, when known
            call = _tried(by_id.get(str(r.get("spec_id") or r.get("task_id"))))
            why = str(r.get("error") or r.get("status") or "")[:200]
            lines.append(f"- {who}: did not succeed{kind}: {why}{_printed(r.get('output'))}{call}")
            continue
        out = r.get("output")
        text = out if isinstance(out, str) else json.dumps(out, default=str, ensure_ascii=False)
        text = " ".join(str(text).split())
        lines.append(f"- {who} returned: {text[:MAX_ENTRY_CHARS]}{'…' if len(text) > MAX_ENTRY_CHARS else ''}")
    digest = "\n".join(lines)
    return digest[:MAX_DIGEST_CHARS]


def stage_untrusted(results: Iterable[Mapping[str, Any]]) -> bool:
    """True when any successful task of the stage returned something an outsider may have written."""
    return any(
        output_untrusted(str(r.get("capability") or ""))
        for r in _entries(results)
        if r.get("success") is not False and r.get("status") not in ("failed", "skipped", "cancelled")
    )


def taint_stage(tasks: list[TaskSpec]) -> list[TaskSpec]:
    """Mark every non-chat task of a stage planned from untrusted results: each asks again, once-only."""
    for t in tasks:
        if (t.capability or "").startswith("chat."):
            continue
        t.metadata = {**(t.metadata or {}), TAINTED_INPUTS_KEY: [STAGE_TAINT_PARAM]}
    return tasks
