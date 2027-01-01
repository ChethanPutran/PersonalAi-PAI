"""ONE validation service for scheduled actions (REST, chat builtin, consent, firing).

A schedule is a promise to run something later WITHOUT the user watching, so everything that
could be wrong is checked up front and the reasons are returned as field errors:

  * the capability exists in the user's live capability index and may be scheduled at all;
  * the target device belongs to the user and provides it (and, if none is given, a connected
    one that does is picked);
  * the parameters satisfy the capability's JSON schema (same check the planner uses);
  * timing is sane (future ``fire_at``, valid cron/timezone, >= 60 s between plugin runs);
  * a DRY RUN of the real authorization pipeline, as a scheduled run, says whether the action
    is blocked (never schedulable), needs the user's standing consent, or can run freely.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from pydantic import BaseModel, Field

from pai.common.enums.integrations import MCP_EXECUTOR
from pai.common.enums.permission import Origin
from pai.planning.references import contains_reference
from pai.planning.script.scheduled import SCRIPT_RUN, ScheduledScript
from pai.plugins.policies import ASK_EACH_USE_SCHEDULE_REASON
from pai.security.authorization.context import ScopeContext
from pai.security.authorization.decision import DecisionEffect
from pai.security.consent.binding import BOUND_PARAMETERS

REMINDER_CAPABILITY = "system.notifications.show"  # the classic reminder: always schedulable
DEVICE_EXECUTOR = "device_executor"
MIN_PLUGIN_INTERVAL_SECONDS = 60
MIN_REMINDER_INTERVAL_SECONDS = 10
MAX_PARAMETERS_BYTES = 16_384
MAX_SCRIPT_BYTES = 262_144  # a stored script: its text, its calls and what is known of their tools
SKILL_ACTION_PREFIX = "skill."  # a skill as one schedulable action: skill.<skill id>
CRON_FIELD_COUNT = 5  # standard five-field cron
# A schedule must not be able to create/delete schedules or tasks (self-replication).
_NOT_SCHEDULABLE_PREFIXES = ("schedule.", "task.")
_RISK_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}

Risk = Literal["low", "medium", "high", "critical"]


class FieldError(BaseModel):
    field: str
    message: str


class ScheduleValidationError(Exception):
    """Carries every problem found (not just the first)."""

    def __init__(self, errors: list[FieldError]) -> None:
        self.errors = errors
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in errors))


class ScheduleSpec(BaseModel):
    """What is being validated: the user-controlled part of a schedule."""

    title: str = ""
    kind: Literal["one_shot", "cron", "interval"]
    fire_at: datetime | None = None
    cron: str | None = None
    interval_seconds: int | None = None
    timezone: str = "UTC"
    capability: str = REMINDER_CAPABILITY
    parameters: dict[str, Any] = Field(default_factory=dict)
    target_device_id: str | None = None
    planned_script: bool = False  # PAI itself put the script there: compiled for a plan, or stored already

    @classmethod
    def from_row(cls, row: Any) -> ScheduleSpec:
        fire_at = row.fire_at
        if fire_at is not None and fire_at.tzinfo is None:
            # Stored as UTC; SQLite hands it back without a zone. Left naive, _check_timing would read it
            # as the schedule's LOCAL time (5.5 h off in Asia/Kolkata) and call a future time "in the past".
            fire_at = fire_at.replace(tzinfo=UTC)
        return cls(
            title=row.title,
            kind=row.kind,
            fire_at=fire_at,
            cron=row.cron,
            interval_seconds=row.interval_seconds,
            timezone=row.timezone or "UTC",
            capability=row.capability,
            parameters=dict(row.parameters or {}),
            target_device_id=row.target_device_id,
            planned_script=row.capability == SCRIPT_RUN,
        )


class Preflight(BaseModel):
    """Outcome of a dry-run authorization as a scheduled run."""

    effect: Literal["allow", "approval_required", "deny"]
    risk: Risk = "low"
    reason: str = ""

    @property
    def requires_consent(self) -> bool:
        return self.effect == "approval_required"

    @property
    def blocked(self) -> bool:
        return self.effect == "deny" or self.risk == "critical"

    @property
    def blocked_reason(self) -> str | None:
        if self.effect == "deny":
            return self.reason or "blocked by security policy"
        if self.risk == "critical":
            return "critical-risk actions cannot be scheduled"
        return None

    def then(self, step: Preflight, where: str) -> Preflight:
        """The outcome of this and one more step: blocked or needing approval as soon as one is, with the highest risk."""
        risk = max_risk(self.risk, step.risk)
        if step.blocked:
            return Preflight(effect="deny", risk=risk, reason=f"{where}: {step.blocked_reason}")
        if step.requires_consent and not self.requires_consent:
            return Preflight(effect="approval_required", risk=risk, reason=f"{where}: {step.reason}")
        return self.model_copy(update={"risk": risk})


class ValidatedSchedule(BaseModel):
    """The normalized result: what to store."""

    capability: str
    target_device_id: str | None
    plugin_id: str | None
    executor: str | None
    risk: Risk
    requires_consent: bool
    parameters: dict[str, Any]
    fire_at: datetime | None


class SchedulableCapability(BaseModel):
    """One entry of GET /schedules/capabilities."""

    id: str
    name: str = ""  # what people call it, when the id says little (a skill)
    description: str = ""
    plugin_id: str = ""
    device_ids: list[str] = Field(default_factory=list)
    parameters_schema: dict[str, Any] = Field(default_factory=dict)
    requires_consent: bool = False
    risk: Risk = "low"
    schedulable: bool = True
    blocked_reason: str | None = None
    on_device: bool = Field(default=False, exclude=True)  # runs on one of ``device_ids``, not on the server


class SkillStepCall(BaseModel):
    """One step of a scheduled skill: a call with every value filled in, and where it runs."""

    title: str
    capability: str
    parameters: dict[str, Any]
    plugin_id: str
    device_id: str
    executor_id: str
    keep_going: bool = False  # the skill goes on when this step fails


class SkillPlan(BaseModel):
    """What one scheduled run of a skill does: its steps in the order they run."""

    skill_id: str
    version: int
    values: dict[str, Any]
    steps: list[SkillStepCall]


class ScriptRun(BaseModel):
    """What one scheduled run of a script does."""

    script: ScheduledScript
    at: datetime  # what the script sees as now
    devices: list[str]  # the ones it works on


class FireTarget(BaseModel):
    """Where a due schedule will run, resolved NOW (the index may have changed since creation)."""

    plugin_id: str
    device_id: str
    executor_id: str
    preflight: Preflight
    skill: SkillPlan | None = None  # the action is a skill
    script: ScriptRun | None = None  # the action is a script

    @property
    def requires_device(self) -> bool:
        return self.executor_id == DEVICE_EXECUTOR


class SkillActions(Protocol):
    """Skills as schedulable actions (``pai.skills.scheduled`` implements it)."""

    async def catalog(
        self, user_id: str, actions: Mapping[str, SchedulableCapability]
    ) -> list[SchedulableCapability]: ...

    async def validate(self, user_id: str, spec: ScheduleSpec) -> ValidatedSchedule: ...

    async def resolve(self, row: Any) -> FireTarget: ...


class ScriptActions(Protocol):
    """Scripts as scheduled actions (``pai.scheduler.scripts`` implements it)."""

    async def validate(self, user_id: str, spec: ScheduleSpec) -> ValidatedSchedule: ...

    async def resolve(self, row: Any) -> FireTarget: ...


def max_risk(a: str, b: str) -> Risk:
    """The higher of two risk levels."""
    return a if _RISK_ORDER.get(a, 0) >= _RISK_ORDER.get(b, 0) else b  # type: ignore[return-value]


class ScheduleValidator:
    def __init__(
        self,
        *,
        capability_router: Any,
        device_manager: Any,
        security_manager: Any,
        confirming_builtins: Mapping[str, str] | None = None,
    ) -> None:
        self.router = capability_router
        # Built-ins that ask first (capability id -> reason): the SAME mapping the TaskManager gates on (ISS-0141).
        self.confirming_builtins: Mapping[str, str] = confirming_builtins if confirming_builtins is not None else {}
        self.devices = device_manager
        self.security = security_manager
        self.skills: SkillActions | None = None  # wired in app_context; None = skills cannot be scheduled
        self.scripts: ScriptActions | None = None  # the same for scripts

    # ------------------------------------------------------------------ catalog

    async def catalog(self, user_id: str) -> list[SchedulableCapability]:
        index = await self.router.describe_capabilities_with_schema(user_id)
        out: list[SchedulableCapability] = []
        reminder = index.get(REMINDER_CAPABILITY) or {}
        out.append(
            SchedulableCapability(
                id=REMINDER_CAPABILITY,
                description=reminder.get("description") or "Show a reminder notification on your device.",
                plugin_id=(reminder.get("targets") or [{}])[0].get("plugin_id", ""),
                device_ids=[t["device_id"] for t in reminder.get("targets", [])],
                parameters_schema=reminder.get("parameters") or {"type": "object", "properties": {}},
                requires_consent=False,
                risk="low",
                schedulable=True,
                on_device=True,
            )
        )
        for cap_id in sorted(index):
            if cap_id == REMINDER_CAPABILITY or cap_id.startswith(_NOT_SCHEDULABLE_PREFIXES):
                continue
            entry = index[cap_id]
            targets = entry.get("targets") or []
            if not targets:
                continue
            first = targets[0]
            pre = await self.preflight(
                user_id=user_id,
                capability=cap_id,
                plugin_id=first["plugin_id"],
                device_id=first["device_id"],
                executor_id=first["executor_id"],
                parameters={},
            )
            out.append(
                SchedulableCapability(
                    id=cap_id,
                    description=entry.get("description") or "",
                    plugin_id=first["plugin_id"],
                    device_ids=sorted({t["device_id"] for t in targets}),
                    parameters_schema=entry.get("parameters") or {"type": "object", "properties": {}},
                    requires_consent=pre.requires_consent,
                    risk=pre.risk,
                    schedulable=not pre.blocked,
                    blocked_reason=pre.blocked_reason,
                    on_device=first["executor_id"] == DEVICE_EXECUTOR,
                )
            )
        if self.skills is not None:
            out += await self.skills.catalog(user_id, {entry.id: entry for entry in out})
        return out

    # ------------------------------------------------------------------ validate

    async def validate(
        self,
        user_id: str,
        spec: ScheduleSpec,
        *,
        now: datetime | None = None,
    ) -> ValidatedSchedule:
        now = now or datetime.now(UTC)
        errors: list[FieldError] = []
        is_reminder = spec.capability == REMINDER_CAPABILITY

        fire_at = self._check_timing(spec, is_reminder, now, errors)
        self._check_parameters_size(spec, errors)

        if is_reminder:
            device = await self._check_owned_device(user_id, spec.target_device_id, errors)
            self._raise(errors)
            return ValidatedSchedule(
                capability=REMINDER_CAPABILITY,
                target_device_id=device,
                plugin_id=None,
                executor=DEVICE_EXECUTOR,
                risk="low",
                requires_consent=False,
                parameters=dict(spec.parameters),
                fire_at=fire_at,
            )

        if spec.capability.startswith(SKILL_ACTION_PREFIX) and self.skills is not None:
            self._raise(errors)
            validated = await self.skills.validate(user_id, spec)
            self._check_parameters_size(spec.model_copy(update={"parameters": validated.parameters}), errors)
            self._raise(errors)
            return validated.model_copy(update={"fire_at": fire_at})

        if spec.capability == SCRIPT_RUN and self.scripts is not None and spec.planned_script:
            self._raise(errors)
            return (await self.scripts.validate(user_id, spec)).model_copy(update={"fire_at": fire_at})

        if spec.capability.startswith(_NOT_SCHEDULABLE_PREFIXES):
            errors.append(
                FieldError(field="capability", message="a schedule cannot create, change or delete schedules or tasks")
            )
            self._raise(errors)

        index = await self.router.describe_capabilities_with_schema(user_id)
        entry = index.get(spec.capability)
        if entry is None:
            errors.append(
                FieldError(
                    field="capability",
                    message=(f"'{spec.capability}' is not available for your devices and enabled plugins"),
                )
            )
            self._raise(errors)

        target = await self._pick_target(user_id, spec, entry, errors)
        self.check_parameters(spec.capability, spec.parameters, entry, errors)
        self._raise(errors)
        assert target is not None

        pre = await self.preflight(
            user_id=user_id,
            capability=spec.capability,
            plugin_id=target["plugin_id"],
            device_id=target["device_id"],
            executor_id=target["executor_id"],
            parameters=spec.parameters,
        )
        if pre.blocked:
            errors.append(FieldError(field="capability", message=f"cannot be scheduled: {pre.blocked_reason}"))
            self._raise(errors)
        return ValidatedSchedule(
            capability=spec.capability,
            target_device_id=target["device_id"],
            plugin_id=target["plugin_id"],
            executor=target["executor_id"],
            risk=pre.risk,
            requires_consent=pre.requires_consent,
            parameters=dict(spec.parameters),
            fire_at=fire_at,
        )

    # ------------------------------------------------------------------ preflight

    async def preflight(
        self,
        *,
        user_id: str,
        capability: str,
        plugin_id: str,
        device_id: str,
        executor_id: str,
        parameters: dict[str, Any],
        path_follows: bool = False,
    ) -> Preflight:
        """Dry-run the REAL authorization pipeline as a scheduled run. No audit, no token.

        ``path_follows``: the file is known only when the schedule runs. Its folder is checked then; until then the
        action needs approval."""
        if contains_reference(parameters):
            # A reference reads an earlier task of a plan; a scheduled run has no plan, so it would run with a literal object.
            return Preflight(effect="deny", risk="low", reason="a scheduled action cannot use another task's output")
        if capability in BOUND_PARAMETERS:
            # Approved per command, once or for a session: nobody is there to approve a scheduled run.
            return Preflight(effect="deny", risk="high", reason="it needs your approval every time it runs")
        policies = getattr(self.security, "plugin_policies", None)
        if policies is not None and await policies.asks_each_use(plugin_id, capability):
            # The admin asks for approval each time this plugin is used: nobody is there to approve a scheduled run.
            return Preflight(effect="deny", risk="high", reason=ASK_EACH_USE_SCHEDULE_REASON)
        manifest_risk = self._manifest_risk(plugin_id, capability)
        if executor_id != DEVICE_EXECUTOR and capability in self.confirming_builtins:
            # A built-in that asks first waits for a dialog nobody sees on a scheduled run (timeout, failed every
            # firing). Say so up front: it runs only under the user's standing consent (ISS-0141).
            return Preflight(
                effect="approval_required",
                risk=max_risk("medium", manifest_risk),
                reason=self.confirming_builtins[capability],
            )
        if executor_id == MCP_EXECUTOR and manifest_risk in ("high", "critical"):
            # Sending, sharing or deleting at a service is approved each time: nobody is there on a scheduled run.
            return Preflight(effect="deny", risk=manifest_risk, reason="it needs your approval every time it runs")
        if executor_id not in (DEVICE_EXECUTOR, MCP_EXECUTOR):
            # Server plugins and built-ins skip device authorization in TaskManager.run too.
            return Preflight(effect="allow", risk=manifest_risk)
        if path_follows:
            return Preflight(
                effect="approval_required", risk=max_risk("medium", manifest_risk), reason="its file is known when it runs"
            )
        decision = await self.security.authorize(
            user_id=user_id,
            plugin_id=plugin_id,
            capability=capability,
            device_id=device_id,
            plugin_manifest=None,
            parameters=parameters,
            scope=ScopeContext(allowed_devices=[device_id]),  # the validated, user-owned target
            origin=Origin.SCHEDULED,
            approved=False,
            dry_run=True,
        )
        risk = max_risk(str(getattr(decision.risk_level, "value", decision.risk_level)), manifest_risk)
        effect = {
            DecisionEffect.ALLOW: "allow",
            DecisionEffect.DENY: "deny",
            DecisionEffect.APPROVAL_REQUIRED: "approval_required",
        }[decision.effect]
        return Preflight(effect=effect, risk=risk, reason=decision.reason)  # type: ignore[arg-type]

    async def resolve_for_fire(self, row: Any) -> FireTarget:
        """Resolve a due schedule against the CURRENT index (capability/device may have changed)."""
        if row.capability == SCRIPT_RUN and self.scripts is not None:
            return await self.scripts.resolve(row)  # it can need several devices
        device_id = row.target_device_id
        if row.executor == DEVICE_EXECUTOR and device_id and not await self.devices.is_connected(device_id):
            # The index holds only connected devices, so nothing can be looked up now. The caller applies the missed-run
            # rules to a device that is away; the denial counts only if it connects between the two looks.
            away = Preflight(effect="deny", reason="the device was not connected")
            return FireTarget(
                plugin_id="", device_id=device_id, executor_id=DEVICE_EXECUTOR, preflight=away
            )
        if row.capability.startswith(SKILL_ACTION_PREFIX) and self.skills is not None:
            return await self.skills.resolve(row)
        index = await self.router.describe_capabilities_with_schema(row.user_id)
        entry = index.get(row.capability)
        if entry is None:
            raise ScheduleValidationError(
                [FieldError(field="capability", message=f"'{row.capability}' is no longer available")]
            )
        targets = entry.get("targets") or []
        chosen = next((t for t in targets if t["device_id"] == row.target_device_id), None)
        if chosen is None:
            raise ScheduleValidationError(
                [FieldError(field="target_device_id", message="the target device no longer provides this capability")]
            )
        pre = await self.preflight(
            user_id=row.user_id,
            capability=row.capability,
            plugin_id=chosen["plugin_id"],
            device_id=chosen["device_id"],
            executor_id=chosen["executor_id"],
            parameters=dict(row.parameters or {}),
        )
        return FireTarget(
            plugin_id=chosen["plugin_id"],
            device_id=chosen["device_id"],
            executor_id=chosen["executor_id"],
            preflight=pre,
        )

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _raise(errors: list[FieldError]) -> None:
        if errors:
            raise ScheduleValidationError(errors)

    def _manifest_risk(self, plugin_id: str, capability: str) -> Risk:
        try:
            manifest = self.security.plugin_manager.get_manifest(plugin_id)
            spec = manifest.get_capability(capability) if manifest else None
            return str(getattr(spec.risk, "value", spec.risk)) if spec else "low"  # type: ignore[return-value]
        except Exception:  # noqa: BLE001 - an unreadable manifest means low risk
            return "low"

    async def _check_owned_device(
        self,
        user_id: str,
        device_id: str | None,
        errors: list[FieldError],
    ) -> str | None:
        if not device_id:
            return None
        owned = {getattr(d, "id", None) for d in await self.devices.list_devices(user_id)}
        if device_id not in owned:
            errors.append(FieldError(field="target_device_id", message="unknown device"))
            return None
        return device_id

    async def _pick_target(
        self,
        user_id: str,
        spec: ScheduleSpec,
        entry: dict[str, Any],
        errors: list[FieldError],
    ) -> dict[str, Any] | None:
        targets: list[dict[str, Any]] = entry.get("targets") or []
        if spec.target_device_id:
            match = next((t for t in targets if t["device_id"] == spec.target_device_id), None)
            if match is None:
                errors.append(
                    FieldError(
                        field="target_device_id",
                        message=(f"that device does not provide '{spec.capability}' (or is not yours)"),
                    )
                )
            return match
        for t in targets:  # prefer a connected device
            if t["executor_id"] != DEVICE_EXECUTOR or await self.devices.is_connected(t["device_id"]):
                return t
        errors.append(
            FieldError(field="target_device_id", message=(f"no connected device of yours provides '{spec.capability}'"))
        )
        return None

    @staticmethod
    def _check_parameters_size(spec: ScheduleSpec, errors: list[FieldError]) -> None:
        try:
            most = MAX_SCRIPT_BYTES if spec.planned_script else MAX_PARAMETERS_BYTES
            if len(json.dumps(spec.parameters)) > most:
                errors.append(FieldError(field="parameters", message="parameters are too large"))
        except (TypeError, ValueError):
            errors.append(FieldError(field="parameters", message="parameters must be plain JSON"))

    @staticmethod
    def check_parameters(
        capability: str, parameters: dict[str, Any], entry: dict[str, Any], errors: list[FieldError]
    ) -> None:
        """Add what is wrong with ``parameters`` for this capability."""
        from pai.planning.goal_decomposer import GoalDecomposer  # the planner's own check

        try:
            GoalDecomposer._validate_params(capability, parameters, entry.get("parameters") or {})
        except ValueError as exc:
            errors.append(FieldError(field="parameters", message=str(exc)))

    @staticmethod
    def _check_timing(
        spec: ScheduleSpec,
        is_reminder: bool,
        now: datetime,
        errors: list[FieldError],
    ) -> datetime | None:
        try:
            tz = ZoneInfo(spec.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            errors.append(FieldError(field="timezone", message=f"unknown timezone '{spec.timezone}'"))
            tz = ZoneInfo("UTC")
        fire_at: datetime | None = None
        if spec.kind == "one_shot":
            if spec.fire_at is None:
                errors.append(FieldError(field="fire_at", message="required for a one-shot schedule"))
            else:
                fire_at = spec.fire_at if spec.fire_at.tzinfo else spec.fire_at.replace(tzinfo=tz)
                fire_at = fire_at.astimezone(UTC)
                if fire_at <= now:
                    errors.append(FieldError(field="fire_at", message="must be in the future"))
        elif spec.kind == "interval":
            floor = MIN_REMINDER_INTERVAL_SECONDS if is_reminder else MIN_PLUGIN_INTERVAL_SECONDS
            if not spec.interval_seconds or spec.interval_seconds < floor:
                errors.append(FieldError(field="interval_seconds", message=f"must be at least {floor} seconds"))
        else:  # cron
            expr = (spec.cron or "").strip()
            if not expr or not croniter.is_valid(expr):
                errors.append(FieldError(field="cron", message="not a valid cron expression"))
            elif len(expr.split()) != CRON_FIELD_COUNT:
                # Also for reminders: a seconds field would get round their 10 s interval floor.
                errors.append(
                    FieldError(
                        field="cron",
                        message=("use the 5-field form (minute hour day month weekday); seconds are not allowed"),
                    )
                )
            elif not is_reminder:
                itr = croniter(expr, now.astimezone(tz))
                first, second = itr.get_next(datetime), itr.get_next(datetime)
                if (second - first) < timedelta(seconds=MIN_PLUGIN_INTERVAL_SECONDS):
                    errors.append(
                        FieldError(
                            field="cron",
                            message=(f"runs more often than every {MIN_PLUGIN_INTERVAL_SECONDS} seconds"),
                        )
                    )
        return fire_at
