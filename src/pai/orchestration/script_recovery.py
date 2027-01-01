"""Going on with a script after a step failed because of its own call (PAI-ORCH-044, section 7).

The model gets its script back with what happened and writes the whole script again. The new one runs like any script, but
a call that is done is not made a second time (``pai.planning.script.calls``). When the failure may be repaired at all is
decided by ``pai.planning.recovery``, as for JSON plans: a denial or a lost device is never worked around.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Protocol

from loguru import logger

from pai.orchestration.execution_context import ExecutionContext
from pai.planning.lessons import MAX_PITFALLS, from_failure_classes
from pai.planning.models import Plan, TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import (
    REPLAN_KIND,
    carried_after_failure,
    failure_class_of,
    replan_decision,
    replan_stage,
)
from pai.planning.script.calls import CallLog
from pai.planning.script.history import ScriptSoFar, notes_of
from pai.planning.script.prepared import StepOutcome
from pai.planning.script.runner import ScriptRunner
from pai.planning.staging import stage_digest, taint_stage
from pai_trace.tracer import get_tracer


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


class ScriptRecoveryHost(Protocol):
    """What going on needs from ``TaskOrchestrator``."""

    planner: Planner
    replan_max_attempts: int

    def _emit_status(self, context: ExecutionContext, stage: str, message: str, **details: Any) -> None: ...

    async def _run_part(self, run: Any, plan: Plan, stage: int) -> Any: ...

    async def _record_plan_started(self, plan: Any, context: ExecutionContext, stage: int) -> None: ...

    async def _record_plan_ended(self, plan: Any, status: str, result: dict[str, Any] | None) -> None: ...

    def _get_id(self, value: Any) -> str: ...

    def _is_chat_task(self, task: Any) -> bool: ...


class ScriptRecovery:
    """Repairs a script that did not get to the end."""

    def __init__(self, host: ScriptRecoveryHost) -> None:
        self.host = host

    async def repair(self, run: RunOfScript) -> None:
        """Write and run the script again, as often as allowed. What a new script did replaces the old in ``run``;
        without a better script the failures stand."""
        for attempt in range(1, self.host.replan_max_attempts + 1):
            unanswered = [entry for entry in run.results if entry.get("spec_id") not in run.handled]
            decision = replan_decision(
                {"results": unanswered}, replans_used=attempt - 1, max_replans=self.host.replan_max_attempts
            )
            if not decision.allowed:
                if decision.failed:
                    logger.info("Not going on with plan {}: {}", self.host._get_id(run.plan), decision.reason)
                return
            if not await self._go_on(run, decision.failed, attempt):
                return

    async def _go_on(self, run: RunOfScript, failed: list[dict[str, Any]], attempt: int) -> bool:
        """One new script. False when there is none to run."""
        script, calls = run.script, run.calls
        if script is None or calls is None:
            return False
        async with get_tracer().span(
            "orchestrator.script_goes_on",
            plan_id=self.host._get_id(run.plan),
            attempt=attempt,
            failed_steps=[entry.get("spec_id") for entry in failed],
        ) as span:
            self.host._emit_status(run.context, "replanning", "A step did not work as planned; trying another way...")
            plan = await self.host.planner.go_on_with_script(
                getattr(run.plan, "goal", "") or "",
                dict(getattr(run.plan, "context", None) or {}),
                self._so_far(run, script, calls),
            )
            if plan is None:
                span.set_attribute("outcome", "no_script")
                return False
            steps = [task for task in plan.tasks if not self.host._is_chat_task(task)]
            if not steps:  # it says what is not possible, or asks: the failures stand
                span.set_attribute("outcome", "nothing_to_run")
                run.chat_tasks, run.script = list(plan.tasks), None
                return False
            # Its values may come from what the model was shown: no approval from before answers for them.
            taint_stage(steps)
            stage = replan_stage(run.stage, attempt)
            calls.go_on(stage)
            plan.metadata.update(
                {
                    "goal_id": run.context.request_id,
                    "parent_plan_id": self.host._get_id(run.plan),
                    "kind": REPLAN_KIND,
                    "version": attempt + 1,
                }
            )
            span.set_attribute("replacement_plan_id", plan.id)
            context = dataclasses.replace(run.context, stage=stage)
            await self.host._record_plan_started(plan, context, stage)
            part = await self.host._run_part(run, plan, stage)
            done = {"completed": list(part.completed), "failed": list(part.failed)}
            await self.host._record_plan_ended(plan, "failed" if part.failed else "completed", done)
            self._learn(run.plan, failed)
            self._take_over(run, part, calls, failed)
            span.set_attribute("outcome", "failed" if part.failed else "completed")
            span.set_attribute("reused", sum(bool(entry.get("reused")) for entry in part.results))
            return True

    @staticmethod
    def _so_far(run: RunOfScript, script: ScriptRunner, calls: CallLog) -> ScriptSoFar:
        """What the model is shown: the script with what happened, and what its calls returned."""
        entries = [{key: value for key, value in entry.items() if key != "stage"} for entry in run.results]
        return ScriptSoFar(
            script=script.note_steps(notes_of(run.outcomes, entries)),
            results=stage_digest(entries, calls.as_made(run.tool_tasks)),
            calls=calls,
            next_call=script.next_call,
        )

    @staticmethod
    def _take_over(run: RunOfScript, part: RunOfScript, calls: CallLog, failed: list[dict[str, Any]]) -> None:
        """The new script stands for the request now. What the old one changed and the new one leaves out is kept: it
        happened."""
        left = list(calls.left_over())
        note = carried_after_failure({}, failed)["results"][-1]
        run.results[:] = [*left, note, *part.results]
        run.completed[:] = [*(str(entry["spec_id"]) for entry in left), *part.completed]
        run.failed[:] = part.failed
        run.tool_tasks, run.chat_tasks, run.script = part.tool_tasks, part.chat_tasks, part.script
        run.outcomes, run.not_needed, run.handled = part.outcomes, part.not_needed, part.handled
        run.replanned = True

    @staticmethod
    def _learn(plan: Any, failed: list[dict[str, Any]]) -> None:
        """What had to be repaired, as fixed codes: kept with the goal if the whole run then works."""
        metadata = getattr(plan, "metadata", None)
        learned = [pitfall.value for pitfall in from_failure_classes(failure_class_of(one).value for one in failed)]
        if learned and isinstance(metadata, dict):
            metadata["corrections"] = list(dict.fromkeys([*(metadata.get("corrections") or []), *learned]))[
                :MAX_PITFALLS
            ]


__all__ = ["ScriptRecovery"]
