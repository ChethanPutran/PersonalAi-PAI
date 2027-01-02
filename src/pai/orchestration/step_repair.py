"""Corrects a step that failed on a wrong value while its plan is still running (design PAI-ORCH-039 5).

The rules are in ``planning/step_repair.py``; the looks are those of exploring (``orchestration/looks.py``). A corrected
call is an ordinary task: same capability, same device, checked like a planned step, authorized by ``TaskManager`` and
marked as built from untrusted values, so no remembered approval answers for it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from loguru import logger

from pai.common.enums.llm import LLMRouteName
from pai.common.enums.permission import Origin
from pai.llm.models import LLMMessage, LLMRequest
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.looks import LookRunner, LookState
from pai.planning.explore import ExploreStop, folders_named, may_look, tools_to_show
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.planning.planner import Planner
from pai.planning.recovery import REPLAN_NOTE_CAPABILITY, REPLANNABLE, failure_class_of, fingerprint
from pai.planning.step_repair import (
    RepairBudget,
    RepairEnd,
    RepairLimits,
    RepairReply,
    RepairReplyError,
    changed_parameters,
    invented_values,
    parse_repair_reply,
    repair_refusal,
)
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.skills.run import SkillStrategy
from pai.tasks.failure import NEEDS_THE_USER, FailureClass
from pai.tasks.manager import TaskManager
from pai.tasks.models import TASK_CANCELLED, TaskResult
from pai_trace.tracer import get_tracer

STEP_REPAIR_PROMPT_ID = "planning.step_repair"
STEP_REPAIR_NOTE_ID = "step_repair"
_TAINT_PARAM = "step_repair"  # recorded in ``tainted_inputs``: the values were chosen after a failure
_MAX_TOOLS = 6
_MAX_BAD_REPLIES = 2
_REPLY_TOKENS = 800
_TEMPERATURE = 0.1
_CHARS_PER_TOKEN = 4  # rough, for the trace only
_ERROR_CHARS = 600
_RESULT_CHARS = 2000  # of the steps before the failed one
_PATH_PARAMETERS = ("path", "source", "destination")


class StepRepairHost(Protocol):
    """What repairing needs from ``TaskOrchestrator``."""

    planner: Planner
    task_manager: TaskManager
    step_repair_limits: RepairLimits | None

    def _request_strategy(self) -> Any: ...

    def _emit_status(self, context: ExecutionContext, stage: str, message: str, **details: Any) -> None: ...

    def is_cancel_requested(self, request_id: str) -> bool: ...


class RepairedRun(Protocol):
    """The part of ``StageRun`` a repair tells about."""

    plan: Any
    context: ExecutionContext


@dataclasses.dataclass
class _Attempt:
    """The repair of one step."""

    spec: TaskSpec
    failed: TaskResult
    context: ExecutionContext
    state: LookState
    evidence: str  # what the model may take values from
    claimed: set[str]  # paths other unfinished steps use
    tries: int = 0
    answers: int = 0
    end: RepairEnd = RepairEnd.GAVE_UP
    result: TaskResult | None = None
    changed: list[str] = dataclasses.field(default_factory=list)
    values: dict[str, Any] = dataclasses.field(default_factory=dict)  # of the call that worked


class StepRepairer:
    """The repairs of one plan. ``notes`` says what was corrected, for the reply."""

    def __init__(
        self, host: StepRepairHost, limits: RepairLimits, goal: str, planning_context: Mapping[str, Any]
    ) -> None:
        self.host = host
        self.limits = limits
        self.goal = goal
        self.planning_context = planning_context
        self.corrected: list[dict[str, Any]] = []
        #: The failures that were corrected: their steps now report success, but their lesson did not prevent them.
        self.failures: list[tuple[str, FailureClass]] = []

    @property
    def _decomposer(self) -> GoalDecomposer:
        return self.host.planner.goal_decomposer

    async def repair(
        self,
        spec: TaskSpec,
        result: TaskResult,
        context: ExecutionContext,
        *,
        depends: Mapping[str, Any],
        unfinished: Sequence[TaskSpec],
    ) -> TaskResult | None:
        """The result of the corrected call, or None to keep ``result``. Never raises for a model or a tool that
        fails: the step then fails as it would have."""
        try:
            failure = await self._failure_of(result)
            refusal = repair_refusal(spec, failure, origin=context.origin, stage=context.stage)
            if refusal is not None or self.host.is_cancel_requested(context.request_id):
                return None
            if context.repair_budget is None:
                context.repair_budget = RepairBudget(limits=self.limits)
            if not context.repair_budget.take_step():
                return None
            return await self._repair(spec, result, failure, context, context.repair_budget, depends, unfinished)
        except Exception as exc:  # noqa: BLE001 - a repair is an extra attempt: the original failure still stands
            logger.warning("Repairing step {} of request {} failed: {}", spec.id, context.request_id, exc)
            return None

    async def _repair(
        self,
        spec: TaskSpec,
        result: TaskResult,
        failure: FailureClass,
        context: ExecutionContext,
        budget: RepairBudget,
        depends: Mapping[str, Any],
        unfinished: Sequence[TaskSpec],
    ) -> TaskResult | None:
        async with get_tracer().span(
            "dag.step_repair", task_id=spec.id, capability=spec.capability, failure_class=failure.value
        ) as span:
            self.host._emit_status(context, "repairing", "Trying to fix a step...", step=spec.id)
            attempt = await self._start(spec, result, context, depends, unfinished)
            attempt.state.shown = await self._helped_before(attempt)
            history = [LLMMessage(role="user", content=await self._prompt(attempt, depends))]
            try:
                await self._loop(attempt, history, budget)
            finally:
                budget.worked_seconds += attempt.state.worked_seconds
                span.set_attribute("end", attempt.end.value)
                span.set_attribute("tries", attempt.tries)
                span.set_attribute("answers", attempt.answers)
                span.set_attribute("looks", attempt.state.looks)
                span.set_attribute("changed_parameters", attempt.changed)
                span.set_attribute("prompt_tokens_estimated", attempt.state.prompt_tokens)
                span.set_attribute("worked_seconds", round(attempt.state.worked_seconds, 1))
            if attempt.end is RepairEnd.REPAIRED:
                self.failures.append((spec.capability or "", failure))
                await self._remember(attempt, failure)
                self.corrected.append(
                    {
                        "step": spec.id,
                        "capability": spec.capability,
                        "changed": {
                            name: {"was": spec.parameters.get(name), "now": attempt.values.get(name)}
                            for name in attempt.changed
                        },
                    }
                )
            return attempt.result

    async def _helped_before(self, attempt: _Attempt) -> list[str]:
        """The tools to show, those that repaired this capability before first (PAI-MEM-014)."""
        shown = attempt.state.shown
        lessons = getattr(getattr(self.host, "memory_manager", None), "repair_lessons", None)
        if lessons is None:
            return shown
        try:
            helped = await lessons.looks_for(attempt.context.user_id, attempt.spec.capability or "")
        except Exception as exc:  # noqa: BLE001 - only an order of tools
            logger.warning("Step repair: lessons could not be read: {}", exc)
            return shown
        first = [c for c in helped if c in attempt.state.allowed]
        return [*first, *(c for c in shown if c not in first)][:_MAX_TOOLS]

    async def _remember(self, attempt: _Attempt, failure: FailureClass) -> None:
        """Learn which look made the corrected call work. Only for a request the user made themselves."""
        memory = getattr(self.host, "memory_manager", None)
        context = attempt.context
        if memory is None or context.origin is not Origin.USER_DIRECT:
            return
        await memory.remember_repair(
            context.user_id,
            capability=attempt.spec.capability or "",
            before=attempt.spec.parameters,
            after=attempt.values,
            failure_class=failure,
            looked_with=[str(r.get("capability")) for r in attempt.state.results],
            session_id=context.session_id,
            goal=context.goal or "",
            device_id=(attempt.result.device_id if attempt.result else None) or attempt.spec.preferred_device,
            request_id=context.request_id,
        )

    async def _failure_of(self, result: TaskResult) -> FailureClass:
        """The class the task manager recorded, else the same classification of the error text."""
        task = await self.host.task_manager.store.get(result.task_id)
        recorded = getattr(task, "failure_class", None) if task else None
        return failure_class_of({"failure_class": recorded, "error": result.error})

    async def _start(
        self,
        spec: TaskSpec,
        result: TaskResult,
        context: ExecutionContext,
        depends: Mapping[str, Any],
        unfinished: Sequence[TaskSpec],
    ) -> _Attempt:
        decomposer = self._decomposer
        offered = await decomposer.capability_router.describe_capabilities_with_schema(context.user_id)
        allowed = {c: e for c, e in offered.items() if may_look(c)}
        families = [spec.capability or ""]
        if any(name in spec.parameters for name in _PATH_PARAMETERS):
            families.append("files.list")
        state = LookState(
            goal=self.goal,
            context=context,
            planning_context={**self.planning_context, "user_id": context.user_id},
            allowed=allowed,
            shown=tools_to_show(self.goal, allowed, first=families, limit=_MAX_TOOLS),
            devices=await decomposer._online_devices(context.user_id),
            default_device=result.device_id or spec.preferred_device,
            folders=folders_named(context.goal or ""),
            calls={fingerprint(spec.capability, spec.parameters)},
            id_prefix=f"fix_s{context.stage}_{spec.id}",
        )
        evidence = " ".join([str(result.error or ""), json.dumps(depends, ensure_ascii=False, default=str)])
        claimed = {
            str(other.parameters[name])
            for other in unfinished
            for name in _PATH_PARAMETERS
            if isinstance(other.parameters.get(name), str)
        }
        return _Attempt(spec=spec, failed=result, context=context, state=state, evidence=evidence, claimed=claimed)

    async def _prompt(self, attempt: _Attempt, depends: Mapping[str, Any]) -> str:
        decomposer, spec = self._decomposer, attempt.spec
        offered = await decomposer.capability_router.describe_capabilities_with_schema(attempt.context.user_id)
        entry = offered.get(spec.capability or "") or {}
        about = " ".join(str(entry.get("description") or "").split())
        schema = json.dumps(entry.get("parameters") or {}, ensure_ascii=False)
        happened = [
            f"Failed call: {spec.capability} {json.dumps(spec.parameters, ensure_ascii=False, default=str)}",
            f"Why: {str(attempt.failed.error or '')[:_ERROR_CHARS]}",
        ]
        if depends:
            happened.append(
                f"Earlier steps returned: {json.dumps(depends, ensure_ascii=False, default=str)[:_RESULT_CHARS]}"
            )
        runner = self._runner()
        rendered: str = decomposer.prompts.get(STEP_REPAIR_PROMPT_ID).render(
            capability_block=f"{spec.capability}: {about}\nparameters: {schema}",
            tools_block=runner.tools_block(attempt.state, attempt.state.shown),
            devices_block=decomposer._devices_block(attempt.state.devices),
            goal=decomposer.prompt_guard.inspect_request(user_text=self.goal).user_text,
            failure_block=runner.data("\n".join(happened)),
        )
        return rendered

    def _runner(self) -> LookRunner:
        return LookRunner(self._decomposer, self.host.task_manager, self._run_looks)

    async def _run_looks(self, specs: list[TaskSpec], context: ExecutionContext) -> dict[str, dict[str, Any]]:
        """Looks inside a running plan: its request id is taken in the scheduler, so they go to the task manager."""
        done: dict[str, dict[str, Any]] = {}
        for spec in specs:
            result = await self.host.task_manager.run(spec, context=context, wait=True)
            if result is not None:
                done[spec.id] = {**result.model_dump(mode="json"), "failure_class": await self._failure_of(result)}
        return done

    # ── the loop ─────────────────────────────────────────────────────────

    async def _loop(self, attempt: _Attempt, history: list[LLMMessage], budget: RepairBudget) -> None:
        bad = 0
        while attempt.answers < self.limits.max_answers and attempt.tries < self.limits.max_tries:
            if self.host.is_cancel_requested(attempt.context.request_id):
                attempt.end = RepairEnd.CANCELLED
                return
            text = await self._ask(attempt, history, budget)
            if text is None:
                return
            attempt.answers += 1
            try:
                reply = parse_repair_reply(text)
            except RepairReplyError as err:
                bad += 1
                if bad >= _MAX_BAD_REPLIES:
                    attempt.end = RepairEnd.UNUSABLE
                    return
                history += self._turn(text[:500], f"Your answer could not be used: {err}. Answer with one JSON object.")
                continue
            bad = 0
            if reply.give_up:
                return
            if reply.looks:
                told = await self._look(attempt, reply)
            else:
                told = await self._retry(attempt, reply)
            if told is None:
                return
            history += self._turn(reply.model_dump_json(exclude_defaults=True), told)
        attempt.end = RepairEnd.LIMIT

    @staticmethod
    def _turn(answer: str, told: str) -> list[LLMMessage]:
        return [LLMMessage(role="assistant", content=answer), LLMMessage(role="user", content=told)]

    async def _ask(self, attempt: _Attempt, history: list[LLMMessage], budget: RepairBudget) -> str | None:
        """The model's next answer, or None with ``attempt.end`` set."""
        state = attempt.state
        state.prompt_tokens += sum(len(m.content) for m in history) // _CHARS_PER_TOKEN
        left = budget.seconds_left - state.worked_seconds
        if left <= 0:
            attempt.end = RepairEnd.LIMIT
            return None
        started = time.monotonic()
        try:
            request = LLMRequest(messages=list(history), temperature=_TEMPERATURE, max_tokens=_REPLY_TOKENS)
            response = await asyncio.wait_for(
                self._decomposer.llm.generate_request(request, route=LLMRouteName.PLANNER_STEP_REPAIR), timeout=left
            )
        except TimeoutError:
            attempt.end = RepairEnd.LIMIT
            return None
        except Exception as exc:  # noqa: BLE001 - the step then fails as it would have
            logger.warning("Step repair: the model call failed: {}", exc)
            attempt.end = RepairEnd.UNUSABLE
            return None
        finally:
            state.worked_seconds += time.monotonic() - started
        return response.content or ""

    async def _look(self, attempt: _Attempt, reply: RepairReply) -> str | None:
        runner, state = self._runner(), attempt.state
        seen = len(state.results)
        told = await runner.look(state, reply.looks)
        attempt.evidence += " " + json.dumps(
            [r.get("output") for r in state.results[seen:]], ensure_ascii=False, default=str
        )
        if state.stop is ExploreStop.DENIED:
            attempt.end = RepairEnd.DENIED
            return None
        if state.stop is not None:
            return None
        return told

    async def _retry(self, attempt: _Attempt, reply: RepairReply) -> str | None:
        """Run the corrected call. What to tell the model, or None when the repair is over."""
        spec, values = attempt.spec, dict(reply.retry or {})
        try:
            checked = await self._decomposer.fixed_task(
                spec.capability or "",
                values,
                attempt.state.planning_context,
                title=spec.title or spec.name,
                device=spec.preferred_device,
            )
        except ValueError as err:
            return f"That call cannot be made: {str(err)[:_ERROR_CHARS]}"
        values = checked.parameters
        key = fingerprint(spec.capability, values)
        if key in attempt.state.calls:
            return "That exact call was already made. Change a value or give up."
        changed = changed_parameters(spec.parameters, values)
        invented = invented_values(spec.parameters, values, goal=self.goal, evidence=attempt.evidence)
        if invented:
            return f"The user wrote {', '.join(invented)}. Use only a value an error, a result or a look showed."
        if any(n in _PATH_PARAMETERS and str(values.get(n)) in attempt.claimed for n in changed):
            return "Another step of the plan uses that path. Choose another or give up."
        attempt.state.calls.add(key)
        attempt.tries += 1
        attempt.changed = changed
        marks = dict(spec.metadata or {})
        marks[TAINTED_INPUTS_KEY] = sorted({*(marks.get(TAINTED_INPUTS_KEY) or []), _TAINT_PARAM})
        corrected = dataclasses.replace(spec, parameters=values, metadata=marks)
        # Nothing approved the first call for this one, and no earlier run's task stands for it.
        context = dataclasses.replace(attempt.context, pre_approved=False, admin_pre_approval=False, adopted_tasks={})
        result = await self.host.task_manager.run(corrected, context=context, wait=True)
        if result is None:
            return None
        if result.success:
            attempt.end, attempt.result, attempt.values = RepairEnd.REPAIRED, result, values
            return None
        failure = await self._failure_of(result)
        if failure in NEEDS_THE_USER or result.error == TASK_CANCELLED:
            attempt.end, attempt.result = RepairEnd.DENIED, result  # the no is the step's result: never worked around
            return None
        if failure not in REPLANNABLE:
            attempt.result = result  # it may have taken effect: this is what happened to the step
            return None
        attempt.evidence += " " + str(result.error or "")
        error = " ".join(str(result.error or "").split())[:_ERROR_CHARS]
        return f"The corrected call failed too:\n{self._runner().data(error)}"

    def note(self) -> dict[str, Any] | None:
        """What was corrected, as a result the reply reads: the user must not think the first value was used."""
        if not self.corrected:
            return None
        return {
            "task_id": STEP_REPAIR_NOTE_ID,
            "status": "completed",
            "capability": REPLAN_NOTE_CAPABILITY,
            "success": True,
            "output": {"say_which_values_were_replaced": self.corrected},
        }


def step_repairer_for(host: StepRepairHost, run: RepairedRun) -> StepRepairer | None:
    """The repairer of one plan, or None: switched off, or the steps are a user's own (a skill)."""
    limits = host.step_repair_limits
    if limits is None or isinstance(host._request_strategy(), SkillStrategy):
        return None
    goal = getattr(run.plan, "goal", "") or run.context.goal or ""
    return StepRepairer(host, limits, goal, getattr(run.plan, "context", None) or {})


__all__ = ["STEP_REPAIR_PROMPT_ID", "StepRepairHost", "StepRepairer", "step_repairer_for"]
