"""Scripts that run on a schedule (PAI-ORCH-045, 5.2 and 5.3).

Made once by the script compiler, approved once by the user, then run without a model. Every call is checked when the
schedule is made and again before each run, the way a scheduled action is. Nothing in a run waits for an answer: what
the approval does not cover fails.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import BaseModel

from pai.common.enums.integrations import SERVER_TARGET
from pai.llm.cost import current_user
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_models import DagResult
from pai.planning.goal_decomposer import GoalDecomposer
from pai.planning.models import TaskSpec
from pai.planning.script.models import Printed
from pai.planning.script.prepared import PreparesSteps, RunsSteps
from pai.planning.script.runner import ScriptRunner, StoredScriptError
from pai.planning.script.scheduled import SCRIPT_RUN, ScheduledScript
from pai.planning.script.table import makes_path, takes_file
from pai.planning.script.unattended import NOTIFICATION
from pai.scheduler.validation import (
    DEVICE_EXECUTOR,
    FieldError,
    FireTarget,
    Preflight,
    ScheduleSpec,
    ScheduleValidationError,
    ScheduleValidator,
    ScriptRun,
    ValidatedSchedule,
)
from pai.security.scopes.filesystem import request_paths
from pai.tasks.manager import NEVER_ASKS_KEY
from pai.tasks.models import TaskResult

#: What runs a script, where a plugin is named.
SCRIPTS_GROUP = "scripts"
#: Of what a script printed, at most this much is kept.
MAX_KEPT_CHARS = 4_000
_DEPENDS = "what it does depends on what it finds"

#: Shows a notification to the user: title, text, and the device or ``None`` for wherever they are; the step's id.
Shows = Callable[[str, str, str | None, str], Awaitable[TaskResult]]


class RunsPlans(Protocol):
    """What is used of the DAG scheduler."""

    async def execute(
        self, tasks: list[TaskSpec], context: ExecutionContext, *, script: PreparesSteps, runs: RunsSteps
    ) -> DagResult:
        """Run the steps of a script."""


class ScriptEnded(BaseModel):
    """How a run ended."""

    error: str | None = None
    said: str = ""  # what the script printed


def _refused(message: str, field: str = "capability") -> ScheduleValidationError:
    return ScheduleValidationError([FieldError(field=field, message=message)])


class ScheduledScripts:
    """Scripts as scheduled actions: checking and running them."""

    def __init__(
        self, validator: ScheduleValidator, plans: RunsPlans, steps: RunsSteps, *, enabled: Callable[[], bool]
    ) -> None:
        """``plans`` runs a whole script, ``steps`` one step. ``enabled``: ``orchestration.script_schedules`` now."""
        self._validator = validator
        self._plans = plans
        self._steps = steps
        self._enabled = enabled

    # ------------------------------------------------------------------ checking one

    async def validate(self, user_id: str, spec: ScheduleSpec) -> ValidatedSchedule:
        """The normalized schedule of a script; its timing is checked by the caller."""
        script = self._read(spec.parameters)
        target = await self._plan(user_id, script)
        if target.preflight.blocked:
            raise _refused(f"cannot be scheduled: {target.preflight.blocked_reason}")
        devices = _devices(script.steps())
        return ValidatedSchedule(
            capability=SCRIPT_RUN,
            target_device_id=devices[0] if len(devices) == 1 else None,
            plugin_id=target.plugin_id,
            executor=target.executor_id,
            risk=target.preflight.risk,
            requires_consent=target.preflight.requires_consent,
            parameters=dict(spec.parameters),
            fire_at=None,
        )

    async def resolve(self, row: Any) -> FireTarget:
        """What a due schedule does now. With a device away: that device, and the caller applies the missed-run rules."""
        script = self._read(row.parameters)
        for device in _devices(script.steps()):
            if not await self._validator.devices.is_connected(device):
                away = Preflight(effect="deny", reason="the device was not connected")
                return FireTarget(
                    plugin_id=SCRIPTS_GROUP, device_id=device, executor_id=DEVICE_EXECUTOR, preflight=away
                )
        return await self._plan(row.user_id, script)

    def _read(self, parameters: Mapping[str, Any] | None) -> ScheduledScript:
        if not self._enabled():
            raise _refused("scripts on a schedule are turned off on this server")
        try:
            return ScheduledScript.stored_in(parameters)
        except ValueError as err:
            raise _refused(f"{err}; ask for it again") from err

    async def _plan(self, user_id: str, script: ScheduledScript) -> FireTarget:
        """Where the script runs, and whether it may: every call as far as it is known at this moment."""
        now = datetime.now(UTC)
        steps = script.steps()
        try:
            runner = ScriptRunner.from_record(script.record.model_copy(update={"clock": script.record.clock.at(now)}))
        except StoredScriptError as err:
            raise _refused(f"{err}; ask for it again") from err
        offered = await self._validator.router.describe_capabilities_with_schema(user_id)
        owned = {device.id for device in await self._validator.devices.list_devices(user_id)}
        outcome = Preflight(effect="allow")
        for step in steps:
            if step.capability == NOTIFICATION:  # shown like a reminder, which needs no approval
                if step.preferred_device is not None and step.preferred_device not in owned:
                    raise _refused(f"{step.title}: unknown device", "target_device_id")
                continue
            outcome = await self._with_step(outcome, user_id, step, runner, offered)
            if outcome.blocked:
                break
        devices = _devices(steps)
        return FireTarget(
            plugin_id=SCRIPTS_GROUP,
            device_id=devices[0] if devices else SERVER_TARGET,
            executor_id=DEVICE_EXECUTOR if devices else SCRIPTS_GROUP,
            preflight=outcome,
            script=ScriptRun(script=script, at=now, devices=devices),
        )

    async def _with_step(
        self,
        outcome: Preflight,
        user_id: str,
        step: TaskSpec,
        runner: ScriptRunner,
        offered: Mapping[str, Mapping[str, Any]],
    ) -> Preflight:
        """``outcome`` and one more step: its device has the tool, its values fit, and it may run with nobody there."""
        capability = step.capability or ""
        entry = offered.get(capability) or {}
        target = next(
            (one for one in entry.get("targets") or () if step.preferred_device in (None, one["device_id"])), None
        )
        if target is None:
            raise _refused(f"{step.title}: {capability} is not available for your devices and enabled plugins")
        try:
            calls, complete = runner.foreseen(step)
        except ValueError as err:
            raise _refused(f"{step.title}: {err}", "parameters") from err
        for parameters in calls:
            still_open = set(step.script.computed if step.script is not None else ()) - set(parameters)
            schema = GoalDecomposer._schema_without(dict(entry.get("parameters") or {}), still_open)
            errors: list[FieldError] = []
            self._validator.check_parameters(capability, parameters, {"parameters": schema}, errors)
            if errors:
                raise _refused(f"{step.title}: {errors[0].message}", "parameters")
            # Which file it is shows later: one of a listing, or one behind a condition. The run checks it then.
            opens = any(takes_file(capability, name) or makes_path(capability, name) for name in still_open)
            checked = await self._validator.preflight(
                user_id=user_id,
                capability=capability,
                plugin_id=target["plugin_id"],
                device_id=target["device_id"],
                executor_id=target["executor_id"],
                parameters=parameters,
                path_follows=opens and not request_paths(parameters),
            )
            if not complete and not checked.blocked and not checked.requires_consent:
                checked = Preflight(effect="approval_required", risk=checked.risk, reason=_DEPENDS)
            outcome = outcome.then(checked, step.title)
            if outcome.blocked:
                break
        return outcome

    # ------------------------------------------------------------------ running one

    async def run(
        self, run: ScriptRun, context: ExecutionContext, show: Shows, metadata: Mapping[str, Any]
    ) -> ScriptEnded:
        """Run a script that was checked just before.

        Args:
            run: What ``resolve`` returned.
            context: The user, the approval, and the devices it may use.
            show: Shows a notification to the user.
            metadata: Kept with every task, for the history of the schedule.
        """
        record = run.script.record
        runner = ScriptRunner.from_record(
            record.model_copy(update={"clock": record.clock.at(run.at)}), approved_before=True
        )
        marks = {**metadata, NEVER_ASKS_KEY: True}
        steps = [replace(step, metadata={**step.metadata, **marks}) for step in run.script.steps()]
        token = current_user.set(context.user_id)  # a summary counts as the user's usage
        try:
            result = await self._plans.execute(steps, context, script=runner, runs=_Steps(self._steps, show))
        finally:
            current_user.reset(token)
        said = await runner.printed(result.outcomes)
        problems = [_problem(step, result) for step in steps if _went_wrong(step.id, result)]
        if not isinstance(said, Printed):
            problems = problems or [f"line {said.line}: {said.text}"]
            return ScriptEnded(error="; ".join(problems))
        return ScriptEnded(error="; ".join(problems) or None, said=said.text.strip()[:MAX_KEPT_CHARS])


class _Steps:
    """Runs the steps of a script. Its notifications are shown like reminders: also on a phone that is not connected."""

    def __init__(self, inner: RunsSteps, show: Shows) -> None:
        self._inner = inner
        self._show = show

    async def run(self, task_spec: TaskSpec, context: ExecutionContext, wait: bool = True) -> TaskResult | None:
        """Run one step."""
        if task_spec.capability != NOTIFICATION:
            return await self._inner.run(task_spec, context, wait)
        told = task_spec.parameters
        return await self._show(
            str(told.get("title") or ""), str(told.get("message") or ""), task_spec.preferred_device, task_spec.id
        )


def _devices(steps: list[TaskSpec]) -> list[str]:
    """The devices a script works on, in its order. One that only shows a notification need not be there."""
    needed = (step.preferred_device for step in steps if step.capability != NOTIFICATION)
    return list(dict.fromkeys(device for device in needed if device))


def _went_wrong(step: str, result: DagResult) -> bool:
    return step in (*result.failed, *result.skipped) and step not in result.handled


def _problem(step: TaskSpec, result: DagResult) -> str:
    outcome = result.outcomes.get(step.id)
    return f"{step.title}: {(outcome.error if outcome is not None else None) or 'did not run'}"
