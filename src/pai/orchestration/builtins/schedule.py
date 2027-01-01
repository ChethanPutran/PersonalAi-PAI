"""Built-in capabilities for schedule management."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pai.common.ref_match import resolve_ref
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.planning.script.scheduled import DIGEST_KEY, SCHEDULED_SCRIPT_KEY, SCRIPT_RUN, STORED_KEY
from pai.scheduler.validation import (
    REMINDER_CAPABILITY,
    ScheduleSpec,
    ScheduleValidationError,
    ScheduleValidator,
)
from pai.storage.models import ScheduleModel
from pai.storage.repositories.schedule import ScheduleRepository
from pai.utils.structured import parse_structured

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from pai.scheduler.scheduler_service import SchedulerService
    from pai.tasks.models import Task

# How far in the past an absolute `when` may be and still be honoured (slow planning, not a stale request).
PLAN_LATENCY_GRACE_SECONDS = 120


def _parse_when(when: str, tz_name: str) -> datetime:
    dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz_name))
    return dt.astimezone(UTC)


ONE_SHOT_SAME_WITHIN_SECONDS = 60  # two one-shots for the same thing this close together are one request


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _planned_script(task: Task | None, given: dict[str, Any]) -> dict[str, Any]:
    """The script the schedule is to run. It comes with the task from the compiler, never in the parameters, which a
    model or an agent can write."""
    script = ((task.metadata if task is not None else None) or {}).get(SCHEDULED_SCRIPT_KEY)
    if script is None or script["record"]["sha256"] != given.get(DIGEST_KEY):
        raise ValueError("schedule.create: a script is scheduled by asking for it, not with its name")
    return {STORED_KEY: script}


def _same_schedule(row: Any, existing: Iterable[Any]) -> Any | None:
    """An enabled schedule of the user's that is what `row` would be (a duplicate from one request), or None."""
    for e in existing:
        if not e.enabled or e.kind != row.kind or (e.title or "").strip() != (row.title or "").strip():
            continue
        if (e.capability, e.target_device_id, e.parameters or {}) != (
            row.capability,
            row.target_device_id,
            row.parameters or {},
        ):
            continue
        if (e.body or "") != (row.body or "") or e.timezone != row.timezone:
            continue
        if row.kind == "cron" and e.cron == row.cron:
            return e
        if row.kind == "interval" and e.interval_seconds == row.interval_seconds:
            return e
        if row.kind == "one_shot":
            a, b = _utc(e.next_fire_at or e.fire_at), _utc(row.next_fire_at or row.fire_at)
            if a is not None and b is not None and abs((a - b).total_seconds()) <= ONE_SHOT_SAME_WITHIN_SECONDS:
                return e
    return None


def build_schedule_capabilities(
    session_factory: async_sessionmaker[AsyncSession],
    scheduler_service: SchedulerService,
    validator: ScheduleValidator | None = None,
) -> list[BuiltinCapability]:
    async def _create(params: dict[str, Any], *, user_id: str, task: Task | None = None, **_: Any) -> dict[str, Any]:
        """Create a reminder or a scheduled action (chat / voice path).

        Same validation as the REST route. This path can NEVER grant consent: whatever the
        user typed or said (or the model decided), an action that needs approval is created
        waiting for it, and the user approves it in the Reminders screen.
        """
        tz_name = params.get("timezone", "UTC")
        capability = params.get("capability") or REMINDER_CAPABILITY
        plugin_params = parse_structured(params.get("parameters") or {})  # tolerate "{'a': 1}" text
        if not isinstance(plugin_params, dict):
            raise ValueError("schedule.create: 'parameters' must be an object")
        if capability == SCRIPT_RUN:
            plugin_params = _planned_script(task, plugin_params)
        kind = params["repeat"]
        fire_at = None
        if kind == "one_shot":
            now = datetime.now(UTC)
            after = params.get("after_seconds")
            if after is not None:
                # Relative delay ("in 5 seconds"): resolved HERE, at execution time. The model
                # must not do clock arithmetic — planning can take 30 s, so a time it computed
                # from the prompt's clock is already in the past when this runs.
                try:
                    delay = float(after)
                except (TypeError, ValueError):
                    raise ValueError("schedule.create: 'after_seconds' must be a number") from None
                if not 0 < delay <= 366 * 86400:
                    raise ValueError("schedule.create: 'after_seconds' must be between 1 second and a year")
                fire_at = now + timedelta(seconds=delay)
            elif params.get("when"):
                fire_at = _parse_when(params["when"], tz_name)
                lag = (now - fire_at).total_seconds()
                if 0 < lag <= PLAN_LATENCY_GRACE_SECONDS:
                    # An absolute time that went stale only because planning was slow: run it
                    # now rather than refusing a request the user made seconds ago.
                    fire_at = now + timedelta(seconds=2)
            else:
                raise ValueError("schedule.create: 'when' or 'after_seconds' is required for one_shot")

        row = ScheduleModel(
            user_id=user_id,
            target_device_id=params.get("target_device_id"),
            title=params["title"],
            body=params.get("body"),
            kind=kind,
            timezone=tz_name,
            capability=capability,
            # A reminder keeps its text in title/body (the notification capability reads it).
            # Any other capability gets ONLY the parameters the user asked for.
            parameters=(
                {"title": params["title"], "body": params.get("body", "")}
                if capability == REMINDER_CAPABILITY
                else dict(plugin_params)
            ),
            catch_up=params.get("catch_up", "once"),
            misfire_grace_seconds=(
                int(params["misfire_grace_seconds"]) if params.get("misfire_grace_seconds") is not None else None
            ),
            enabled=True,
            fire_at=fire_at,
            interval_seconds=int(params["interval_seconds"])
            if kind == "interval" and params.get("interval_seconds")
            else None,
            cron=params.get("cron") if kind == "cron" else None,
        )
        if kind == "interval" and not row.interval_seconds:
            raise ValueError("schedule.create: 'interval_seconds' required for interval")
        if kind == "cron" and not row.cron:
            raise ValueError("schedule.create: 'cron' required for cron")

        if validator is not None:
            try:
                v = await validator.validate(
                    user_id,
                    ScheduleSpec(
                        title=row.title,
                        kind=kind,
                        fire_at=fire_at,
                        cron=row.cron,
                        interval_seconds=row.interval_seconds,
                        timezone=tz_name,
                        capability=capability,
                        parameters=row.parameters,
                        target_device_id=row.target_device_id,
                        planned_script=capability == SCRIPT_RUN,
                    ),
                )
            except ScheduleValidationError as exc:
                raise ValueError(
                    "schedule.create: " + "; ".join(f"{e.field}: {e.message}" for e in exc.errors)
                ) from exc
            row.capability, row.target_device_id, row.parameters = v.capability, v.target_device_id, v.parameters
            row.requires_consent, row.risk, row.executor = v.requires_consent, v.risk, v.executor
            if v.fire_at is not None:
                row.fire_at = v.fire_at
        elif capability != REMINDER_CAPABILITY:
            raise ValueError("schedule.create: scheduled actions are not available")

        row.next_fire_at = scheduler_service.compute_initial_next(row)

        async with session_factory() as session:
            repo = ScheduleRepository(session)
            same = _same_schedule(row, await repo.list_for_user(user_id))
            duplicate = same is not None
            if same is None:
                await repo.create(row)
                await session.commit()
            else:
                # The planner can emit the same schedule twice for one request: answer with the one that exists.
                row = same

        result = {
            "id": row.id,
            "title": row.title,
            "kind": row.kind,
            "capability": row.capability,
            "next_fire_at": row.next_fire_at.isoformat() if row.next_fire_at else None,
            "requires_consent": bool(row.requires_consent),
        }
        if duplicate:
            result["duplicate"] = True
            result["note"] = "You already have exactly this schedule, so no second one was created."
        if row.requires_consent:
            result["message"] = (
                "Created, but it will not run until you approve it: open the Reminders screen "
                "and approve this scheduled action. Approval cannot be given by voice or chat."
            )
        return result

    async def _list(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        async with session_factory() as session:
            repo = ScheduleRepository(session)
            rows = await repo.list_for_user(user_id)
        return {
            "schedules": [
                {
                    "id": r.id,
                    "title": r.title,
                    "kind": r.kind,
                    "enabled": r.enabled,
                    "next_fire_at": r.next_fire_at.isoformat() if r.next_fire_at else None,
                    "cron": r.cron,
                }
                for r in rows
            ]
        }

    async def _delete(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        async with session_factory() as session:
            repo = ScheduleRepository(session)
            # The planner cannot know a UUID (trace 74ab03249dc9): accept the id or the reminder's title.
            row = resolve_ref(
                params["schedule_id"],
                await repo.list_for_user(user_id),
                id_of=lambda r: r.id,
                name_of=lambda r: r.title,
                noun="schedule",
            )
            if row is None:
                raise ValueError(f"Schedule {params['schedule_id']} not found")
            deleted_id = row.id
            await repo.delete(deleted_id)
            await session.commit()
        return {"deleted": deleted_id}

    return [
        BuiltinCapability(
            id="schedule.create",
            description=(
                "Create a reminder or scheduled action. Use for "
                "'remind me at X', 'schedule Y for tomorrow', "
                "'every Monday remind me to Z'. Set 'repeat' to "
                "one_shot, interval, or cron. For one_shot: if the user gives a DELAY "
                "('in 5 seconds', 'after 10 minutes') set 'after_seconds' to the number of seconds "
                "and do NOT compute a time yourself (the server resolves it when it runs); only "
                "for a clock time ('at 12pm', 'tomorrow 9am') set 'when' (ISO 8601 with a UTC "
                "offset, e.g. '2026-11-15T12:00:00Z'). For cron, "
                "set 'cron' (min hour dom month dow) + 'timezone'. By default it "
                "shows a reminder notification. To schedule an ACTION instead (e.g. take a "
                "photo every morning) set 'capability' to the capability id and 'parameters' "
                "to its parameters; actions that need approval are created waiting for the "
                "user to approve them in the Reminders screen (you cannot approve them)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Name of the schedule; a reminder shows it as the notification title.",
                    },
                    "body": {
                        "type": "string",
                        "description": "Reminder text shown under the title (reminders only; ignored for an action).",
                    },
                    "repeat": {
                        "type": "string",
                        "enum": ["one_shot", "interval", "cron"],
                        "description": (
                            "one_shot fires once (needs 'when' or 'after_seconds'): use it unless the user asks for "
                            "a repetition ('every', 'daily'); 'at 6pm' alone is one_shot. interval fires every "
                            "'interval_seconds', cron on the 'cron' expression."
                        ),
                    },
                    "when": {
                        "type": "string",
                        "description": "Absolute clock time, ISO 8601 with UTC offset. Not for delays.",
                    },
                    "after_seconds": {
                        "type": "number",
                        "description": "Delay from now in seconds (for 'in/after N ...').",
                    },
                    "cron": {
                        "type": "string",
                        "description": "Five-field cron 'min hour dom month dow', read in 'timezone' (repeat=cron only).",
                    },
                    "interval_seconds": {
                        "type": "integer",
                        "description": "Seconds between runs (repeat=interval only; required there).",
                    },
                    "timezone": {
                        "type": "string",
                        "default": "UTC",
                        "description": "IANA zone (e.g. Europe/Berlin) for 'cron' and for a 'when' without offset.",
                    },
                    "target_device_id": {
                        "type": "string",
                        "description": "Device to run the action on; omit to let the server choose a capable device.",
                    },
                    "capability": {
                        "type": "string",
                        "description": "Capability id to run on schedule; omit for a plain reminder notification.",
                    },
                    "parameters": {
                        "type": "object",
                        "description": "Parameters of 'capability' (an object); a reminder uses title/body instead.",
                    },
                },
                "required": ["title", "repeat"],
            },
            output={
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "kind": {"type": "string"},
                    "capability": {"type": "string"},
                    "next_fire_at": {"type": "string"},
                    "requires_consent": {"type": "boolean"},
                    "message": {"type": "string"},
                    "duplicate": {"type": "boolean"},
                    "note": {"type": "string"},
                },
            },
            handler=_create,
        ),
        BuiltinCapability(
            id="schedule.list",
            description=(
                "List all of the user's reminders and scheduled actions: id, title, kind (one_shot, interval, cron), "
                "whether it is enabled, the next fire time (ISO 8601, UTC) and the cron expression."
            ),
            parameters={"type": "object", "properties": {}},
            output={
                "type": "object",
                "properties": {
                    "schedules": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "title": {"type": "string"},
                                "kind": {"type": "string"},
                                "enabled": {"type": "boolean"},
                                "next_fire_at": {"type": "string"},
                                "cron": {"type": "string"},
                            },
                        },
                    }
                },
            },
            handler=_list,
        ),
        BuiltinCapability(
            id="schedule.delete",
            description=(
                "Delete a reminder/schedule. schedule_id is its id (from schedule.list or schedule.create) or, "
                "if the id is not known, its exact title as the user said it; never invent an id."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "schedule_id": {
                        "type": "string",
                        "description": "The schedule's id, or its exact title when the id is not known.",
                    }
                },
                "required": ["schedule_id"],
            },
            output={"type": "object", "properties": {"deleted": {"type": "string"}}},
            handler=_delete,
        ),
    ]


PLUGIN = BuiltinPlugin(
    id="schedule",
    title="Schedules",
    summaries={"schedule": "Reminders and actions that run later or repeatedly: create, list, cancel"},
    requires=("session_factory", "scheduler_service"),
    trusted_output=("schedule.",),
    build=lambda deps: build_schedule_capabilities(
        session_factory=deps["session_factory"],
        scheduler_service=deps["scheduler_service"],
        validator=deps.get("schedule_validator"),
    ),
)
