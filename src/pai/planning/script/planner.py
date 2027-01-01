"""Makes a plan out of a script the model writes (PAI-ORCH-044, section 8). ``None`` means: plan as JSON instead.

A script that is refused goes back to the model as part of its corrections: for what the language and the tools say
(``author.py``), and here for what only the finished tasks show. Falling back is safe because nothing has run yet.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from loguru import logger

from pai.planning.coverage import coverage_issues
from pai.planning.false_refusal import refusal_feedback
from pai.planning.goal_decomposer import CHAT_ASK_CAPABILITY_ID, CHAT_CAPABILITY_ID, GoalDecomposer, made_up_text
from pai.planning.models import Plan, PlanStatus, TaskSpec
from pai.planning.plan_verifier import PlanVerifier, is_policy_denial
from pai.planning.script.author import ScriptAuthor, ScriptNotWritten, WrittenScript
from pai.planning.script.compile import (
    CompiledScript,
    NotInALoop,
    ScriptNotSupported,
    ValueFromText,
    ValueNotGiven,
    compile_script,
)
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.history import ScriptSoFar
from pai.planning.script.host import RunHost
from pai.planning.script.interpreter import printed
from pai.planning.script.models import Printed, ScriptClock, ScriptIssue
from pai.planning.script.record import SCRIPT_KEY, digest
from pai.planning.staging import EXPAND_CONTEXT_KEY
from pai_trace.tracer import get_tracer

#: A request that goes on from earlier steps is planned as JSON until scripts can do that (phase P6).
_GOES_ON = (EXPAND_CONTEXT_KEY, "recovery", "stage_results", "plan_feedback")
REPLY_ID = "reply"
_MADE_UP = (
    "the text to save was made up: build it from the results of the steps before, or use the user's own words; "
    "if you do not have it, ask(...)"
)

_SAY_OR_ASK = "write what the goal says; when it does not say, the whole script is ask(...)"
_READ_IT = (
    "a program cannot take this value out of a text or another result ({}). End the script with more(\"...\") right after the "
    "call that returns it: you then read it, and write the value itself into the next script"
)
_WITHOUT_LOOP = (
    "this loop cannot run ({}). Write a script that only looks: list everything that could be meant, without a filter or "
    "condition of your own, read the texts, and end it with more(\"...\"). You then see what there is, choose, and write the "
    "call for it without a loop"
)
_DO_SOMETHING = (
    "this script calls no tool and says nothing. Write the calls that reach the goal; when the goal does not say what it "
    "means, the whole script is ask(...)"
)
_REPEATED = (
    "this call failed already with the same values, so it is not made again: change it, first do what it needs, or leave it "
    "out and say with print what is not possible"
)


class _DoesNothing(ScriptNotSupported):
    """Nothing is called, printed or asked."""


class FallbackReason(StrEnum):
    """Why a goal is planned as JSON although scripts are on (trace attribute ``fallback_reason``)."""

    NOT_WRITTEN = "not_written"  # still wrong after the last correction
    NOT_SUPPORTED = "not_supported"  # uses something of a later phase
    NOT_ALLOWED = "not_allowed"  # a rule forbids a step; the model is not asked for a way around it
    ERROR = "error"  # a mistake in PAI


class _NotAllowed(Exception):
    """A rule forbids a step."""


@dataclass(frozen=True, slots=True)
class _Draft:
    """The plan of the last script that was looked at."""

    script: str
    plan: Plan


class ScriptPlanner:
    """Plans a goal as a script."""

    def __init__(self, decomposer: GoalDecomposer, verifier: PlanVerifier) -> None:
        """Both are the planner's own: a script's tasks pass the checks every plan passes."""
        self._author = ScriptAuthor(decomposer)
        self._verifier = verifier

    @staticmethod
    def can_plan(context: dict[str, Any]) -> bool:
        """Whether this is a new request and not one that goes on from earlier steps."""
        return not any(context.get(key) for key in _GOES_ON)

    async def plan(
        self,
        goal: str,
        context: dict[str, Any],
        *,
        changing_loops: bool = False,
        so_far: ScriptSoFar | None = None,
    ) -> Plan | None:
        """The verified plan, or ``None`` when the goal has to be planned as JSON. Never raises.

        ``changing_loops``: a loop may change something (``orchestration.script_changing_loops``).
        ``so_far``: a script for this goal that ran; the new one goes on from there."""
        drafts: list[_Draft] = []

        async def look(written: WrittenScript) -> list[ScriptIssue]:
            try:
                draft = _Draft(written.text, self._plan_of(goal, context, written, changing_loops=changing_loops))
            except ValueNotGiven as open_value:
                return [_issue(f"{open_value.args[0]}; {_SAY_OR_ASK}", open_value.line)]
            except ValueFromText as value:
                if not written.may_continue:
                    raise
                return [_issue(_READ_IT.format(value.args[0]), value.line)]
            except _DoesNothing as silent:
                return [_issue(_DO_SOMETHING, silent.line)]
            except NotInALoop as loop:
                if not written.may_continue:
                    raise
                return [_issue(_WITHOUT_LOOP.format(loop.args[0]), loop.line)]
            drafts.append(draft)
            if so_far is not None and (repeated := so_far.calls.repeated(draft.plan.tasks)):
                return [_issue(_REPEATED, task.script.line if task.script is not None else 1) for task in repeated]
            return await self._issues(goal, written, draft.plan, so_far)

        async with get_tracer().span("planner.script_plan", goal=goal[:200]) as span:
            try:
                written = await self._author.write(goal, context, look, so_far)
            except ScriptNotWritten as why:
                reason, text = FallbackReason.NOT_WRITTEN, str(why)
            except ScriptNotSupported as why:
                reason, text = FallbackReason.NOT_SUPPORTED, str(why)
            except _NotAllowed as why:
                reason, text = FallbackReason.NOT_ALLOWED, str(why)
            except Exception as err:  # noqa: BLE001 - boundary: the JSON planner is there for the user
                logger.exception("Planning as a script failed (script {}): {}", _last(drafts), err)
                reason, text = FallbackReason.ERROR, type(err).__name__
            else:
                plan = drafts[-1].plan
                plan.status = PlanStatus.VERIFIED
                plan.updated_at = datetime.now(UTC)
                span.set_attribute("outcome", "planned")
                span.set_attribute("corrections", written.corrections)
                span.set_attribute("steps", len(plan.tasks))
                return plan
            logger.info("The script was no use ({}): {}", reason.value, text[:200])
            span.set_attribute("outcome", "fallback")
            span.set_attribute("fallback_reason", reason.value)
            span.set_attribute("fallback_detail", text[:300])
            return None

    # -------------------------------------------------------------- the plan

    @staticmethod
    def _plan_of(goal: str, context: dict[str, Any], written: WrittenScript, *, changing_loops: bool) -> Plan:
        """The plan of a script: its steps and the reply, or only the reply or question of a script without steps."""
        clock = ScriptClock(start=datetime.now(UTC), timezone=written.inputs.timezone)
        compiled = compile_script(
            written.program, written.catalogue, written.inputs, clock, goal, changing_loops=changing_loops
        )
        metadata: dict[str, Any] = {"planner": "script"}
        if compiled.tasks:
            metadata[SCRIPT_KEY] = compiled.record.model_dump(mode="json")
            tasks = [*compiled.tasks, _reply(compiled.tasks)]
        else:
            tasks = [_said_now(written, compiled, clock)]
        return Plan(id=f"plan_{uuid.uuid4().hex[:12]}", goal=goal, tasks=tasks, context=context, metadata=metadata)

    async def _issues(
        self, goal: str, written: WrittenScript, plan: Plan, so_far: ScriptSoFar | None
    ) -> list[ScriptIssue]:
        """What the finished tasks show: made-up text, an "I can't" that is wrong, and the rules of the verifier.

        An "I can't" after a script ran is believed. So is a text the model wrote after it looked at the results."""
        if plan.tasks[0].capability == CHAT_ASK_CAPABILITY_ID:
            return []
        if so_far is None and (doubt := refusal_feedback(plan.tasks, written.inputs.chosen_tools)):
            return [_issue(doubt)]
        looked = so_far is not None and so_far.looked
        made_up = [
            issue
            for issue in made_up_text(plan.tasks, goal, written.inputs.history)
            if not (looked and issue.from_results)
        ]
        if made_up:
            lines = {task.id: task.script.line for task in plan.tasks if task.script is not None}
            return [_issue(_MADE_UP, lines.get(issue.task_id, 1)) for issue in made_up]
        verification = await self._verifier.verify(plan)
        if verification["valid"]:
            return []
        found = [str(issue) for issue in verification["issues"]]
        if written.program.wants_more:  # what the goal still asks for comes with the next script
            later = coverage_issues(goal, plan.tasks)
            found = [issue for issue in found if issue not in later]
        if any(is_policy_denial(issue) for issue in found):
            raise _NotAllowed("; ".join(found))
        return [_issue(text) for text in found]


def _reply(steps: Sequence[TaskSpec]) -> TaskSpec:
    """The last step of every plan: tell the user."""
    waited_for = {name for step in steps for name in (*step.depends_on, *step.after)}
    return TaskSpec(
        id=REPLY_ID,
        name="Tell the user",
        capability=CHAT_CAPABILITY_ID,
        parameters={"tone": "friendly"},
        after=[step.id for step in steps if step.id not in waited_for],
    )


def _said_now(written: WrittenScript, compiled: CompiledScript, clock: ScriptClock) -> TaskSpec:
    """The reply or question of a script that uses no tool: everything it says is known already."""
    said = printed(written.program, RunHost(compiled.record.table), clock)
    if not isinstance(said, Printed) or not (said.question or said.text.strip()):
        raise _DoesNothing("a script that does nothing and says nothing", 1)
    if said.question:
        return TaskSpec(
            id=REPLY_ID,
            name="Ask the user",
            capability=CHAT_ASK_CAPABILITY_ID,
            parameters={"question": said.question, "before": said.text.strip()},
        )
    return TaskSpec(
        id=REPLY_ID,
        name="Tell the user",
        capability=CHAT_CAPABILITY_ID,
        parameters={"answer": said.text.strip(), "raw": False},
    )


def _issue(text: str, line: int = 1) -> ScriptIssue:
    return ScriptIssue(code=ScriptErrorCode.WRONG_USE, line=line, text=text)


def _last(drafts: Sequence[_Draft]) -> str:
    """Names the script in the log without showing it."""
    return digest(drafts[-1].script)[:12] if drafts else "none"
