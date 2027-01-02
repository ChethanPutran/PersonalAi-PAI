"""Makes a plan out of a script the model writes (PAI-ORCH-044, section 8). ``None`` means: plan as JSON instead.

A script that is refused goes back to the model as part of its corrections: for what the language and the tools say
(``author.py``), and here for what only the finished tasks show. Falling back is safe because nothing has run yet.
"""

from __future__ import annotations

import re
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
from pai.planning.schedule_checks import SCHEDULE_CAPABILITY_ID, ScheduleNote, schedule_note
from pai.planning.script.author import ScriptAuthor, ScriptNotWritten, WrittenScript
from pai.planning.script.compile import (
    CompiledScript,
    NotInALoop,
    ScheduleMistake,
    ScriptNotSupported,
    ValueFromText,
    ValueNotGiven,
    compile_script,
)
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.given import GIVEN_CONTEXT_KEY, GivenResults
from pai.planning.script.history import ScriptSoFar
from pai.planning.script.host import RunHost
from pai.planning.script.interpreter import arguments_of, printed
from pai.planning.script.judgement import chose_nothing
from pai.planning.script.models import Printed, Replay, ScriptClock, ScriptFailure, ScriptIssue
from pai.planning.script.prepared import StepOutcome
from pai.planning.script.record import SCRIPT_KEY, digest
from pai.planning.script.this_device import DeviceUnclear
from pai.planning.script.unattended import NOTIFICATION
from pai.planning.staging import EXPAND_CONTEXT_KEY
from pai_trace.tracer import get_tracer

#: A request that goes on from earlier steps of a JSON plan is planned as JSON.
_GOES_ON = (EXPAND_CONTEXT_KEY, "recovery", "stage_results", "plan_feedback")
#: The same for a step of a skill, whose earlier results a script can use (``GIVEN_CONTEXT_KEY``).
_STEP_GOES_ON = ("recovery", "plan_feedback")
REPLY_ID = "reply"
CANCEL = "Cancel"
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
    "condition of your own, read the texts (grep and not cat to find or count something in a file that can be big), and end it with more(\"...\"). You then see what there is, choose, and write the "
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
#: Said once: a time that does not fit the words of the goal.
_OTHER_TIME = {
    ScheduleNote.NOT_TOMORROW: '@at does not run tomorrow, as the goal says: write @at("tomorrow 09:00") with the time of the goal',
    ScheduleNote.NOT_ASKED_TO_REPEAT: '@every repeats, and the goal names no repetition: write @at("15:00") for one time',
}
#: Said once: it tells the user now what the goal wants for later.
_NOT_NOW = (
    'this notifies the user now, and the goal wants it later: write @at("21:45") above a function that does it, with the time of '
    "the goal. When the goal gives no time, the whole script is ask(...)"
)
_FOR_LATER = re.compile(
    r"\bremind(?:er)?\b|\b(?:at|for)\s+\d{1,2}(?::\d\d|\s*[ap]\.?m\b)|\bin\s+(?:an?|half an|\d+)\s+(?:min|hour|day)",
    re.IGNORECASE,
)
#: What a step of a skill starts from is known already, so some mistakes show before anything runs.
_READ_AGAIN = (
    "Look at them again: a name or path does not hold what only the text of a file says. You have read the texts, so choose "
    'yourself and write the name you have read: next(f for f in step1 if f.name == "...")'
)
_STOPS = f"with the results you have read this line stops the script ({{}}). {_READ_AGAIN}"
_FITS_NOTHING = (
    f"with the results you have read no condition of this script fits, so it would do nothing. {_READ_AGAIN}. When what is "
    "meant is really not there, say so with print"
)


class _DoesNothing(ScriptNotSupported):
    """Nothing is called, printed or asked."""


class _Stops(ScriptNotSupported):
    """It fails with the results that are there, whatever its own calls return."""

    def __init__(self, why: ScriptFailure) -> None:
        """``why`` it stops."""
        super().__init__(why.text, why.line)
        self.why = why.text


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
    idle: frozenset[str] = frozenset()  # steps that will not be needed, as the results it starts with show


class ScriptPlanner:
    """Plans a goal as a script."""

    def __init__(self, decomposer: GoalDecomposer, verifier: PlanVerifier) -> None:
        """Both are the planner's own: a script's tasks pass the checks every plan passes."""
        self._author = ScriptAuthor(decomposer)
        self._verifier = verifier

    @staticmethod
    def can_plan(context: dict[str, Any]) -> bool:
        """Whether this is a new request or a step of a skill, and not one that goes on from a JSON plan."""
        is_step = isinstance(context.get(GIVEN_CONTEXT_KEY), GivenResults)
        return not any(context.get(key) for key in (_STEP_GOES_ON if is_step else _GOES_ON))

    async def plan(
        self,
        goal: str,
        context: dict[str, Any],
        *,
        changing_loops: bool = False,
        scheduled_scripts: bool = False,
        so_far: ScriptSoFar | None = None,
    ) -> Plan | None:
        """The verified plan, or ``None`` when the goal has to be planned as JSON. Never raises.

        ``changing_loops``: a loop may change something (``orchestration.script_changing_loops``).
        ``scheduled_scripts``: a schedule may run a whole script (``orchestration.script_schedules``).
        ``so_far``: a script for this goal that ran; the new one goes on from there."""
        drafts: list[_Draft] = []
        own_goal = str(context.get(EXPAND_CONTEXT_KEY) or goal)
        doubted = False  # said once: perhaps there really is nothing to do
        timed = False  # said once: only English words are known

        async def look(written: WrittenScript) -> list[ScriptIssue]:
            nonlocal doubted, timed
            try:
                draft = self._draft(
                    goal, context, written, changing_loops=changing_loops, scheduled_scripts=scheduled_scripts
                )
            except ValueNotGiven as open_value:
                return [_issue(f"{open_value.args[0]}; {_SAY_OR_ASK}", open_value.line)]
            except ScheduleMistake as mistake:
                return [_issue(mistake.text, mistake.line)]
            except ValueFromText as value:
                if not written.may_continue:
                    raise
                return [_issue(_READ_IT.format(value.args[0]), value.line)]
            except _Stops as stop:
                return [_issue(_STOPS.format(stop.why), stop.line)]
            except _DoesNothing as silent:
                return [_issue(_DO_SOMETHING, silent.line)]
            except NotInALoop as loop:
                if not written.may_continue:
                    raise
                return [_issue(_WITHOUT_LOOP.format(loop.args[0]), loop.line)]
            drafts.append(draft)
            if so_far is not None and (repeated := so_far.calls.repeated(draft.plan.tasks)):
                return [_issue(_REPEATED, task.script.line if task.script is not None else 1) for task in repeated]
            if not doubted and chose_nothing(_tools(draft.plan), draft.idle, own_goal):
                doubted = True
                return [_issue(_FITS_NOTHING)]
            if not timed and (other_time := _other_time(draft.plan.tasks, own_goal, written)):
                timed = True
                return [other_time]
            return await self._issues(goal, own_goal, written, draft.plan, so_far)

        async with get_tracer().span("planner.script_plan", goal=goal[:200]) as span:
            try:
                written = await self._author.write(goal, context, look, so_far, scheduled_scripts=scheduled_scripts)
            except DeviceUnclear as unclear:
                span.set_attribute("outcome", "asked")
                span.set_attribute("asked", unclear.why.value)
                return _question(goal, context, unclear)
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
    def _draft(
        goal: str,
        context: dict[str, Any],
        written: WrittenScript,
        *,
        changing_loops: bool,
        scheduled_scripts: bool,
    ) -> _Draft:
        """The plan of a script: its steps and the reply, or only the reply or question of a script without steps."""
        clock = ScriptClock(start=datetime.now(UTC), timezone=written.inputs.timezone)
        compiled = compile_script(
            written.program,
            written.catalogue,
            written.inputs,
            clock,
            goal,
            changing_loops=changing_loops,
            scheduled_scripts=scheduled_scripts,
        )
        metadata: dict[str, Any] = {"planner": "script"}
        idle: frozenset[str] = frozenset()
        if compiled.tasks:
            idle = _try_out(written, compiled, clock)
            metadata[SCRIPT_KEY] = compiled.record.model_dump(mode="json")
            tasks = [*compiled.tasks, _reply(compiled.tasks)]
        else:
            tasks = [_said_now(written, compiled, clock)]
        plan = Plan(id=f"plan_{uuid.uuid4().hex[:12]}", goal=goal, tasks=tasks, context=context, metadata=metadata)
        return _Draft(written.text, plan, idle)

    async def _issues(
        self, goal: str, own_goal: str, written: WrittenScript, plan: Plan, so_far: ScriptSoFar | None
    ) -> list[ScriptIssue]:
        """What the finished tasks show: made-up text, an "I can't" that is wrong, and the rules of the verifier.

        ``own_goal``: of a step of a skill only its own words; it need not do what the rest asks for.
        An "I can't" after something ran is believed. So is a text the model wrote after it read the results."""
        if plan.tasks[0].capability == CHAT_ASK_CAPABILITY_ID:
            return []
        read = written.given is not None and bool(written.given.entries)
        if so_far is None and not read and (doubt := refusal_feedback(plan.tasks, written.inputs.chosen_tools)):
            return [_issue(doubt)]
        looked = so_far is not None and so_far.looked
        made_up = [
            issue
            for issue in made_up_text(plan.tasks, goal, written.inputs.history)
            if not (read or (looked and issue.from_results))
        ]
        if made_up:
            lines = {task.id: task.script.line for task in plan.tasks if task.script is not None}
            return [_issue(_MADE_UP, lines.get(issue.task_id, 1)) for issue in made_up]
        verification = await self._verifier.verify(plan)
        if verification["valid"]:
            return []
        found = [str(issue) for issue in verification["issues"]]
        if written.program.wants_more or own_goal != goal:  # the next script or another step does what is missing
            later = set(coverage_issues(goal, plan.tasks))
            tried = written.given is not None and written.given.tried_before
            if not written.program.wants_more and not tried:  # (an earlier try may have done a part)
                later -= set(coverage_issues(own_goal, plan.tasks))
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


def _try_out(written: WrittenScript, compiled: CompiledScript, clock: ScriptClock) -> frozenset[str]:
    """Work out the calls of a script from the results it starts with. What needs a result of its own stays open.

    Returns the steps it will not come to; none when it asks the user something."""
    if not written.program.given:
        return frozenset()
    idle = set()
    host = RunHost(compiled.record.table, _given_outcomes(written))
    for call in written.program.calls:
        answer = arguments_of(written.program, call.id, host, clock)
        if isinstance(answer, ScriptFailure) and answer.cause is None:
            raise _Stops(answer)
        if isinstance(answer, Replay) and not answer.runs:
            idle.add(call.id)
    said = printed(written.program, host, clock)
    return frozenset() if isinstance(said, Printed) and said.question else frozenset(idle)


def _question(goal: str, context: dict[str, Any], unclear: DeviceUnclear) -> Plan:
    """A plan that only asks which device is meant."""
    task = TaskSpec(
        id=REPLY_ID,
        name="Ask which device",
        capability=CHAT_ASK_CAPABILITY_ID,
        parameters={"question": unclear.question, "options": [*unclear.options, CANCEL]},
    )
    return Plan(
        id=f"plan_{uuid.uuid4().hex[:12]}",
        goal=goal,
        tasks=[task],
        context=context,
        metadata={"planner": "script", "asked": unclear.why.value},
        status=PlanStatus.VERIFIED,
    )


def _tools(plan: Plan) -> list[TaskSpec]:
    return [task for task in plan.tasks if task.id != REPLY_ID]


def _given_outcomes(written: WrittenScript) -> dict[str, StepOutcome]:
    """The results a script starts with, by the calls that stand for them."""
    before = written.given.outcomes() if written.given is not None else {}
    return {step: before[label] for step, label in written.program.given.items()}


def _said_now(written: WrittenScript, compiled: CompiledScript, clock: ScriptClock) -> TaskSpec:
    """The reply or question of a script that uses no tool: everything it says is known already."""
    said = printed(written.program, RunHost(compiled.record.table, _given_outcomes(written)), clock)
    if isinstance(said, ScriptFailure) and written.program.given and said.cause is None:
        raise _Stops(said)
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


def _other_time(tasks: Sequence[TaskSpec], goal: str, written: WrittenScript) -> ScriptIssue | None:
    """A schedule that repeats although nobody said so, or is not tomorrow as the goal says; or none where one is meant."""
    told = [task for task in tasks if task.capability == NOTIFICATION]
    if told and _FOR_LATER.search(goal) and not any(task.capability == SCHEDULE_CAPABILITY_ID for task in tasks):
        return _issue(_NOT_NOW, told[0].script.line if told[0].script is not None else 1)
    for task in tasks:
        note = schedule_note(
            [task], goal=goal, history=written.inputs.history, now=datetime.now(UTC), tz_name=written.inputs.timezone
        )
        text = next((text for kind, text in _OTHER_TIME.items() if note and kind in note), None)
        if text is not None:
            return _issue(text, task.script.line if task.script is not None else 1)
    return None


def _issue(text: str, line: int = 1) -> ScriptIssue:
    return ScriptIssue(code=ScriptErrorCode.WRONG_USE, line=line, text=text)


def _last(drafts: Sequence[_Draft]) -> str:
    """Names the script in the log without showing it."""
    return digest(drafts[-1].script)[:12] if drafts else "none"
