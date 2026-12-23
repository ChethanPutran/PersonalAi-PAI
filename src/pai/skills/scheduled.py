"""Skills that run on a schedule (PAI-ORCH-023 5.3).

Nobody is there to answer when a schedule fires, so only a process whose every step is a fixed call that can be checked
in advance may be scheduled: no worded step, no checkpoint, no value read from an earlier step. Each step passes the
schedule check a single action passes, and what the user approves includes the steps themselves: a skill that changed
since then needs a new approval.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from http import HTTPStatus
from typing import Any
from uuid import uuid4

from pai.common.enums.integrations import SERVER_TARGET
from pai.common.enums.skills import OnFailure, SkillKind, SkillRunStatus
from pai.planning.references import find_refs
from pai.scheduler.validation import (
    DEVICE_EXECUTOR,
    SKILL_ACTION_PREFIX,
    FieldError,
    FireTarget,
    Preflight,
    SchedulableCapability,
    ScheduleSpec,
    ScheduleValidationError,
    ScheduleValidator,
    SkillPlan,
    SkillStepCall,
    ValidatedSchedule,
    max_risk,
)
from pai.skills.models import Skill
from pai.skills.run import LaunchStep, SkillLaunch
from pai.skills.service import SkillError, SkillService

#: the group skills are listed under
SKILLS_GROUP = "skills"
#: key of a schedule's parameters that holds the steps the user approved; a skill's own names cannot start with "_"
STEPS_KEY = "_steps"


def why_not(skill: Skill) -> str | None:
    """Why this skill can never run on its own, naming the step; None when nothing in it prevents that."""
    for number, step in enumerate(skill.steps, start=1):
        where = f"Step {number} ({step.label})"
        if step.do is None:
            return f"{where} is written in words. Only steps that always make the same call can run on a schedule."
        if step.checkpoint:
            return f"{where} stops to ask you something, and nobody is there to answer."
        if find_refs(step.arguments):
            return f"{where} uses the result of an earlier step, which cannot be checked in advance."
    return None


def in_order(steps: list[LaunchStep]) -> list[int]:
    """The step numbers in an order in which each comes after the steps it waits for."""
    order: list[int] = []
    waiting = list(range(1, len(steps) + 1))
    while waiting:
        ready = next(n for n in waiting if set(steps[n - 1].after) <= set(order))
        order.append(ready)
        waiting.remove(ready)
    return order


def _refused(field: str, message: str) -> ScheduleValidationError:
    return ScheduleValidationError([FieldError(field=field, message=message)])


def _parameters_schema(skill: Skill) -> dict[str, Any]:
    properties: dict[str, dict[str, Any]] = {}
    for p in skill.parameters:
        properties[p.name] = {"type": "string", "description": p.description}
        if p.default is not None:
            properties[p.name]["default"] = str(p.default)
    return {"type": "object", "properties": properties, "required": [p.name for p in skill.parameters if p.required]}


class ScheduledSkills:
    """Skills as schedulable actions: listing, checking and running them."""

    def __init__(self, service: SkillService, validator: ScheduleValidator) -> None:
        self._service = service
        self._validator = validator

    # ------------------------------------------------------------------ what can be scheduled

    async def catalog(self, user_id: str, actions: Mapping[str, SchedulableCapability]) -> list[SchedulableCapability]:
        """The user's processes, each with why it cannot be scheduled if so. ``actions``: every other action."""
        if not self._service.config.enabled:
            return []
        skills = await self._service.list_all(user_id)
        return [self._entry(s, actions) for s in skills if s.enabled and s.kind is SkillKind.PROCEDURE]

    def _entry(self, skill: Skill, actions: Mapping[str, SchedulableCapability]) -> SchedulableCapability:
        problem = why_not(skill)
        entry = SchedulableCapability(
            id=f"{SKILL_ACTION_PREFIX}{skill.id}",
            name=skill.name,
            description=skill.description,
            plugin_id=SKILLS_GROUP,
            parameters_schema=_parameters_schema(skill),
            schedulable=False,
            blocked_reason=problem,
        )
        if problem is not None:
            return entry
        devices: set[str] | None = None  # the ones that can run every step that needs a device
        for step in skill.steps:
            action = actions.get(step.do or "")
            if action is None:
                entry.blocked_reason = (
                    f"{step.do} is not available for your devices and enabled plugins, or not on a schedule."
                )
                return entry
            if not action.schedulable:
                entry.blocked_reason = f"{step.label}: {action.blocked_reason}"
                return entry
            entry.risk = max_risk(entry.risk, action.risk)
            entry.requires_consent = entry.requires_consent or action.requires_consent
            if action.on_device:
                devices = set(action.device_ids) if devices is None else devices & set(action.device_ids)
        entry.device_ids = [SERVER_TARGET] if devices is None else sorted(devices)
        entry.schedulable = bool(entry.device_ids)
        if not entry.schedulable:
            entry.blocked_reason = "No single device of yours can do every step."
        return entry

    # ------------------------------------------------------------------ checking one

    async def validate(self, user_id: str, spec: ScheduleSpec) -> ValidatedSchedule:
        """The normalized schedule of a skill; its timing is checked by the caller."""
        target, parameters = await self._plan(user_id, spec.capability, spec.parameters, spec.target_device_id)
        if target.preflight.blocked:
            raise _refused("capability", f"cannot be scheduled: {target.preflight.blocked_reason}")
        return ValidatedSchedule(
            capability=spec.capability,
            target_device_id=target.device_id,
            plugin_id=target.plugin_id,
            executor=target.executor_id,
            risk=target.preflight.risk,
            requires_consent=target.preflight.requires_consent,
            parameters=parameters,
            fire_at=None,
        )

    async def resolve(self, row: Any) -> FireTarget:
        """A due schedule against the skill as it is now. Steps that changed are written to the row, which ends an
        approval given for the old ones."""
        target, parameters = await self._plan(row.user_id, row.capability, row.parameters or {}, row.target_device_id)
        if parameters != row.parameters:
            row.parameters = parameters
        return target

    async def _launch(self, user_id: str, capability: str, values: Mapping[str, Any]) -> tuple[Skill, SkillLaunch]:
        try:
            skill = await self._service.get(user_id, capability.removeprefix(SKILL_ACTION_PREFIX))
            problem = why_not(skill)
            if problem is not None:
                raise _refused("capability", f"cannot be scheduled: {problem}")
            return skill, await self._service.prepare(user_id, skill, values)
        except SkillError as err:
            raise _refused(
                "parameters" if err.status == HTTPStatus.UNPROCESSABLE_ENTITY else "capability", str(err)
            ) from err

    async def _plan(
        self, user_id: str, capability: str, parameters: Mapping[str, Any], device_id: str | None
    ) -> tuple[FireTarget, dict[str, Any]]:
        """Where and how the skill runs, and the parameters to store: every value, and the steps as they are now."""
        values = {name: value for name, value in parameters.items() if name != STEPS_KEY}
        skill, launch = await self._launch(user_id, capability, values)
        order = in_order(launch.steps)
        offered = await self._validator.router.describe_capabilities_with_schema(user_id)
        targets = {n: self._targets(launch.steps[n - 1], offered) for n in order}
        device = await self._device(targets, device_id)
        calls: list[SkillStepCall] = []
        outcome = Preflight(effect="allow")
        for number in order:
            step = launch.steps[number - 1]
            call = self._call(step, next((t for t in targets[number] if t["device_id"] == device), targets[number][0]))
            errors: list[FieldError] = []
            self._validator.check_parameters(call.capability, call.parameters, offered[call.capability], errors)
            if errors:
                raise _refused("parameters", f"step {number} ({step.goal}): {errors[0].message}")
            checked = await self._validator.preflight(
                user_id=user_id,
                capability=call.capability,
                plugin_id=call.plugin_id,
                device_id=call.device_id,
                executor_id=call.executor_id,
                parameters=call.parameters,
            )
            calls.append(call)
            outcome = _together(outcome, checked, f"step {number} ({step.goal})")
            if outcome.blocked:
                break
        on_device = any(c.executor_id == DEVICE_EXECUTOR for c in calls)
        target = FireTarget(
            plugin_id=SKILLS_GROUP,
            device_id=device,
            executor_id=DEVICE_EXECUTOR if on_device else SKILLS_GROUP,
            preflight=outcome,
            skill=SkillPlan(skill_id=skill.id, version=skill.version, values=launch.parameters, steps=calls),
        )
        return target, {**launch.parameters, STEPS_KEY: _approved_steps(skill, order)}

    @staticmethod
    def _targets(step: LaunchStep, offered: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
        entry = offered.get(step.do or "")
        if entry is None or not entry.get("targets"):
            raise _refused("capability", f"{step.do} is not available for your devices and enabled plugins")
        return list(entry["targets"])

    async def _device(self, targets: Mapping[int, list[dict[str, Any]]], wanted: str | None) -> str:
        """The one device that runs every step that needs a device (``SERVER_TARGET`` when none does)."""
        able = [
            {t["device_id"] for t in step} for step in targets.values() if step[0]["executor_id"] == DEVICE_EXECUTOR
        ]
        if not able:
            return SERVER_TARGET
        devices: list[str] = sorted(set.intersection(*able))
        if wanted is not None:
            if wanted not in devices:
                raise _refused("target_device_id", "that device cannot do every step of this skill (or is not yours)")
            return wanted
        for device in devices:
            if await self._validator.devices.is_connected(device):
                return device
        raise _refused("target_device_id", "no single connected device of yours can do every step of this skill")

    @staticmethod
    def _call(step: LaunchStep, target: Mapping[str, Any]) -> SkillStepCall:
        return SkillStepCall(
            title=step.goal,
            capability=step.do or "",
            parameters=dict(step.arguments),
            plugin_id=target["plugin_id"],
            device_id=target["device_id"],
            executor_id=target["executor_id"],
            keep_going=step.on_failure is OnFailure.CONTINUE,
        )

    # ------------------------------------------------------------------ running one

    async def run(
        self,
        user_id: str,
        plan: SkillPlan,
        *,
        request_id: str,
        session_id: str,
        call: Callable[[int, SkillStepCall], Awaitable[str | None]],
    ) -> str | None:
        """Run the steps one after another. The first failure ends the run unless the step lets it go on. Returns what
        went wrong, or None."""
        run_id = uuid4().hex
        await self._service.record_start(
            user_id, run_id, plan.skill_id, plan.version, plan.values, request_id=request_id, session_id=session_id
        )
        problems: list[str] = []
        status = SkillRunStatus.STOPPED  # what stays when the server stops in the middle
        try:
            for number, step in enumerate(plan.steps, start=1):
                await self._service.set_current_step(run_id, number)
                error = await call(number, step)
                if error is not None:
                    problems.append(f"Step {number} ({step.title}): {error}")
                    if not step.keep_going:
                        break
            status = SkillRunStatus.FAILED if problems else SkillRunStatus.COMPLETED
        finally:
            await self._service.record_end(user_id, run_id, plan.skill_id, status)
        return "; ".join(problems) or None


def _together(before: Preflight, step: Preflight, where: str) -> Preflight:
    """The outcome of a whole skill: blocked or needing approval as soon as one step is, with the highest risk."""
    risk = max_risk(before.risk, step.risk)
    if step.blocked:
        return Preflight(effect="deny", risk=risk, reason=f"{where}: {step.blocked_reason}")
    if step.requires_consent and not before.requires_consent:
        return Preflight(effect="approval_required", risk=risk, reason=f"{where}: {step.reason}")
    return before.model_copy(update={"risk": risk})


def _approved_steps(skill: Skill, order: list[int]) -> list[dict[str, Any]]:
    """The steps in the order they run, as the author wrote them: what an approval is given for."""
    steps = [skill.steps[number - 1] for number in order]
    return [
        step.model_dump(mode="json", by_alias=True, include={"do", "arguments", "on_failure"}, exclude_defaults=True)
        for step in steps
    ]
