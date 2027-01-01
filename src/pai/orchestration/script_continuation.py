"""Going on with a script: after a step failed because of its own call, or after it ended with ``more(...)`` to see what
its calls returned, or after it should have changed something and chose nothing (PAI-ORCH-044, section 7).

Every time the model gets its script back with what happened and writes the whole script again. The new one runs like any
script, but a call that is done is not made a second time (``pai.planning.script.calls``). Whether a failure may be
repaired at all is decided by ``pai.planning.recovery``, as for JSON plans: a denial or a lost device is never worked
around. How often a script may ask for more is the limit of staged planning.
"""

from __future__ import annotations

import dataclasses
import re
from enum import StrEnum
from typing import Any, Protocol

from loguru import logger

from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.script_reply import without_links
from pai.planning.lessons import MAX_PITFALLS, from_failure_classes
from pai.planning.models import Plan, TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import (
    REPLAN_KIND,
    REPLAN_NOTE_CAPABILITY,
    carried_after_failure,
    failure_class_of,
    replan_decision,
    replan_stage,
)
from pai.planning.script.calls import CallLog
from pai.planning.script.history import ScriptSoFar, WrittenAgain, notes_of, shown_results
from pai.planning.script.models import Printed
from pai.planning.script.prepared import StepOutcome
from pai.planning.script.runner import ScriptRunner
from pai.planning.staging import (
    OFFER_CONTINUE_CONTEXT_KEY,
    continue_offered,
    stage_untrusted,
    taint_stage,
)
from pai.planning.strategies.base import PlanningStrategy
from pai.security.risk.effects import CapabilityEffect, effect_of
from pai.tasks.private_data import EXPLORED_KEY
from pai_trace.tracer import get_tracer

#: What the planner's own answer and question are called in the parameters of the last step.
_SAID = ("answer", "question", "before")
#: A goal with a condition of its own: that nothing had to be done is then an answer (English, like the other checks of
#: goals).
_CONDITION = re.compile(r"\b(?:if|when|whenever|unless|in case|only|any)\b", re.IGNORECASE)


class WentOn(StrEnum):
    """What came of writing a script again (trace attribute ``outcome``)."""

    NO_SCRIPT = "no_script"  # the model has none that passes the checks
    NOTHING_TO_RUN = "nothing_to_run"  # it only says or asks something
    FAILED = "failed"
    COMPLETED = "completed"


class RunOfScript(Protocol):
    """The part of ``StageRun`` this module reads and changes."""

    plan: Any
    context: ExecutionContext
    stage: int
    tool_tasks: list[TaskSpec]
    chat_tasks: list[TaskSpec]
    results: list[dict[str, Any]]
    completed: list[str]
    failed: list[str]
    replanned: bool
    script: ScriptRunner | None
    calls: CallLog | None
    outcomes: dict[str, StepOutcome]
    not_needed: list[str]
    handled: list[str]


class ScriptHost(Protocol):
    """What going on needs from ``TaskOrchestrator``."""

    planner: Planner
    replan_on_failure: bool
    replan_max_attempts: int

    def is_cancel_requested(self, request_id: str) -> bool: ...

    def _request_strategy(self) -> PlanningStrategy: ...

    def _emit_status(self, context: ExecutionContext, stage: str, message: str, **details: Any) -> None: ...

    async def _run_part(self, run: Any, plan: Plan, stage: int) -> Any: ...

    async def _record_plan_started(self, plan: Any, context: ExecutionContext, stage: int) -> None: ...

    async def _record_plan_ended(self, plan: Any, status: str, result: dict[str, Any] | None) -> None: ...

    def _get_id(self, value: Any) -> str: ...

    def _is_chat_task(self, task: Any) -> bool: ...


@dataclasses.dataclass(slots=True)
class _Turn:
    """One more script: why, and what it is called in the records."""

    reason: WrittenAgain
    failed: list[dict[str, Any]]  # what it has to repair
    stage: int  # of the request, for the runtime tasks and the plan record
    record: dict[str, Any]  # metadata of its plan


class ScriptContinuation:
    """Writes and runs the script of one plan again, as long as there is a reason and the limits allow it."""

    def __init__(self, host: ScriptHost, run: RunOfScript) -> None:
        self.host = host
        self.run = run
        self._stage = max(1, run.stage)  # of staged planning: counts the scripts that were written after a look
        self._repairs = 0
        self._parent = host._get_id(run.plan)

    async def go_on(self) -> None:
        """What a new script did replaces the old in ``run``. Without a better script the results stand as they are."""
        while self.run.script is not None and not self.host.is_cancel_requested(self.run.context.request_id):
            turn = self._repair() if self.run.failed else await self._more()
            if turn is None or not await self._take(turn):
                return

    # ------------------------------------------------------------- is there a reason

    def _repair(self) -> _Turn | None:
        """The failed steps, when they may be repaired."""
        if not self.host.replan_on_failure:
            return None
        unanswered = [entry for entry in self.run.results if entry.get("spec_id") not in self.run.handled]
        decision = replan_decision(
            {"results": unanswered}, replans_used=self._repairs, max_replans=self.host.replan_max_attempts
        )
        if not decision.allowed:
            if decision.failed:
                logger.info("Not going on with plan {}: {}", self._parent, decision.reason)
            return None
        self._repairs += 1
        record = {"kind": REPLAN_KIND, "version": self._repairs + 1}
        return _Turn(WrittenAgain.FAILED, decision.failed, replan_stage(self._stage, self._repairs), record)

    async def _more(self) -> _Turn | None:
        """Whether the script got to its ``more(...)`` or chose nothing, and another one may follow."""
        script = self.run.script
        if script is None or not continue_offered(self._planning_context(), False):
            return None
        chose_nothing = self._chose_nothing()
        if not script.wants_more and not chose_nothing:
            return None
        said = await script.printed(self.run.outcomes)
        if not isinstance(said, Printed) or said.question is not None:
            return None
        if said.more is None and not chose_nothing:
            return None
        self._stage += 1
        reason = WrittenAgain.CHOSE_NOTHING if said.more is None else WrittenAgain.ASKED_FOR_MORE
        return _Turn(reason, [], self._stage, {})

    def _chose_nothing(self) -> bool:
        """The script would change something and came to none of it, though the goal names no condition. Mostly the script
        then looked for a name or word the thing does not have."""
        changing = [
            step.id
            for step in self.run.tool_tasks
            if effect_of(step.capability or "", step.parameters) is not CapabilityEffect.READS
        ]
        if not changing or _CONDITION.search(getattr(self.run.plan, "goal", "") or ""):
            return False
        return all(step in self.run.not_needed for step in changing)

    # ------------------------------------------------------------- one more script

    async def _take(self, turn: _Turn) -> bool:
        """Write and run one more script. False when there is none to run."""
        run, script, calls = self.run, self.run.script, self.run.calls
        if script is None or calls is None:
            return False
        async with get_tracer().span(
            "orchestrator.script_goes_on",
            plan_id=self._parent,
            stage=turn.stage,
            reason=turn.reason.value,
            failed_steps=[entry.get("spec_id") for entry in turn.failed],
        ) as span:
            self._tell(turn)
            untrusted = bool(turn.failed) or stage_untrusted(run.results)
            plan = await self.host.planner.go_on_with_script(
                getattr(run.plan, "goal", "") or "", self._planning_context(), self._so_far(script, calls, turn)
            )
            if plan is None:
                span.set_attribute("outcome", WentOn.NO_SCRIPT.value)
                return False
            steps = [task for task in plan.tasks if not self.host._is_chat_task(task)]
            if not steps:  # it answers from what it read, says what is not possible, or asks
                span.set_attribute("outcome", WentOn.NOTHING_TO_RUN.value)
                run.chat_tasks = [_plain_words(task) for task in plan.tasks] if untrusted else list(plan.tasks)
                run.script = None
                return False
            for step in steps:  # the model read results: a search asks before words of the user's files leave
                step.metadata = {**(step.metadata or {}), EXPLORED_KEY: True}
            if untrusted:  # its values may come from what the model was shown: no approval from before answers for them
                taint_stage(steps)
            part = await self._run(plan, turn, calls)
            if turn.failed:
                self._learn(turn.failed)
            self._take_over(part, calls, turn)
            span.set_attribute("replacement_plan_id", plan.id)
            span.set_attribute("outcome", (WentOn.FAILED if part.failed else WentOn.COMPLETED).value)
            span.set_attribute("reused", sum(bool(entry.get("reused")) for entry in part.results))
            return True

    async def _run(self, plan: Plan, turn: _Turn, calls: CallLog) -> RunOfScript:
        """Run a new script as a stored plan of its own."""
        context = self.run.context
        calls.go_on(turn.stage)
        plan.metadata.update({"goal_id": context.request_id, "parent_plan_id": self._parent, **turn.record})
        self._parent = plan.id
        await self.host._record_plan_started(plan, dataclasses.replace(context, stage=turn.stage), turn.stage)
        part: RunOfScript = await self.host._run_part(self.run, plan, turn.stage)
        done = {"completed": list(part.completed), "failed": list(part.failed)}
        await self.host._record_plan_ended(plan, "failed" if part.failed else "completed", done)
        return part

    def _tell(self, turn: _Turn) -> None:
        if turn.failed:
            self.host._emit_status(
                self.run.context, "replanning", "A step did not work as planned; trying another way..."
            )
        else:
            self.host._emit_status(self.run.context, "planning", "Planning the next step from what I found...")

    def _planning_context(self) -> dict[str, Any]:
        """What the planner is told about the request. A plan that was resumed has no context of its own."""
        context, strategy = self.run.context, self.host._request_strategy()
        return {
            **context.to_dict(),
            OFFER_CONTINUE_CONTEXT_KEY: strategy.offers_continue,
            **(getattr(self.run.plan, "context", None) or {}),
            "stage": self._stage,
            "max_stages": strategy.max_stages,
        }

    def _so_far(self, script: ScriptRunner, calls: CallLog, turn: _Turn) -> ScriptSoFar:
        """What the model is shown: the script with what happened, and what its calls returned."""
        entries = [{key: value for key, value in entry.items() if key != "stage"} for entry in self.run.results]
        return ScriptSoFar(
            script=script.note_steps(notes_of(self.run.outcomes, entries)),
            results=shown_results([entry for entry in entries if not self._is_note(entry)], calls),
            calls=calls,
            next_call=script.next_call,
            reason=turn.reason,
        )

    def _take_over(self, part: RunOfScript, calls: CallLog, turn: _Turn) -> None:
        """The new script stands for the request now. What the old one changed and the new one leaves out is kept: it
        happened."""
        run = self.run
        left = list(calls.left_over())
        notes = [entry for entry in run.results if self._is_note(entry)]
        if turn.failed:
            notes.append(carried_after_failure({}, turn.failed)["results"][-1])
            run.replanned = True
        run.results[:] = [*left, *notes, *part.results]
        run.completed[:] = [*(str(entry["spec_id"]) for entry in left), *part.completed]
        run.failed[:] = part.failed
        run.tool_tasks, run.chat_tasks, run.script = part.tool_tasks, part.chat_tasks, part.script
        run.outcomes, run.not_needed, run.handled = part.outcomes, part.not_needed, part.handled

    @staticmethod
    def _is_note(entry: dict[str, Any]) -> bool:
        """What was repaired: for the reply, and no result of a call."""
        return bool(entry.get("capability") == REPLAN_NOTE_CAPABILITY)

    def _learn(self, failed: list[dict[str, Any]]) -> None:
        """What had to be repaired, as fixed codes: kept with the goal if the whole run then works."""
        metadata = getattr(self.run.plan, "metadata", None)
        learned = [pitfall.value for pitfall in from_failure_classes(failure_class_of(one).value for one in failed)]
        if learned and isinstance(metadata, dict):
            metadata["corrections"] = list(dict.fromkeys([*(metadata.get("corrections") or []), *learned]))[
                :MAX_PITFALLS
            ]


def _plain_words(task: TaskSpec) -> TaskSpec:
    """An answer the model wrote after it read someone else's text, without links."""
    parameters = {
        name: without_links(value) if name in _SAID and isinstance(value, str) else value
        for name, value in (task.parameters or {}).items()
    }
    return dataclasses.replace(task, parameters=parameters)


__all__ = ["ScriptContinuation"]
