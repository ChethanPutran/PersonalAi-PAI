"""Scheduler loop — fires schedules into TaskManager."""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from croniter import croniter
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.device import DeviceType
from pai.common.enums.permission import Origin
from pai.common.enums.task import TaskType
from pai.devices.manager import DeviceManager
from pai.executors.manager import ExecutorManager
from pai.notifications.push_service import PushService, PushTokenRepository
from pai.notifications.recorder import Notifier
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.models import TaskSpec
from pai.scheduler import consent as consent_mod
from pai.scheduler.validation import (
    REMINDER_CAPABILITY,
    ScheduleValidationError,
    ScheduleValidator,
    ScriptRun,
    SkillPlan,
    SkillStepCall,
)
from pai.security.audit.models import AuditEventType
from pai.storage.models import ScheduleModel
from pai.storage.repositories.schedule import ScheduleRepository
from pai.tasks.manager import TaskManager
from pai.tasks.models import LastRunStatus, Task, TaskResult, TaskSource, TaskStatus
from pai_trace.tracer import get_tracer

logger = logging.getLogger(__name__)

# How long a background scheduled run may take (beyond the task's own timeout) before it is
# abandoned — e.g. a task that fell back to waiting for a human confirmation nobody gives.
_RUN_GRACE_SECONDS = 120.0
# catch_up="all": most missed runs replayed per tick (the rest stay due and go on the next tick), and
# most occurrences enumerated while counting the stale ones (bounds the work after a long outage).
MAX_REPLAY_PER_TICK = 50
# A skill that ends the same way again within this time is not announced again (one that runs every few minutes).
QUIET_REPEAT = timedelta(minutes=30)
# A run of a script that takes longer is ended: the next one would be skipped for ever.
MAX_SCRIPT_SECONDS = 1800.0
# Of a notification a script worked out, at most this much is shown.
_MAX_TITLE_CHARS, _MAX_BODY_CHARS = 200, 2_000
_MAX_SCAN = 10_000


def _utc(dt: datetime) -> datetime:
    """SQLite hands back naive datetimes; we always wrote UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


_AUDIT_FOR_STATUS = {
    "ok": AuditEventType.SCHEDULE_RUN,
    "skipped_no_consent": AuditEventType.SCHEDULE_SKIPPED,
    "device_offline": AuditEventType.SCHEDULE_SKIPPED,
    "missed": AuditEventType.SCHEDULE_SKIPPED,
    "denied": AuditEventType.SCHEDULE_DENIED,
    "failed": AuditEventType.SCHEDULE_FAILED,
}


class ManualRunOutcome(StrEnum):
    """What a "Run now" request did (`SchedulerService.run_now`)."""

    STARTED = "started"
    ALREADY_RUNNING = "already_running"
    DEVICE_OFFLINE = "device_offline"
    NEEDS_APPROVAL = "needs_approval"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"


class ManualRunResult(BaseModel):
    """The answer to "Run now": started (with the run's request id) or why nothing ran."""

    outcome: ManualRunOutcome
    detail: str = ""
    request_id: str | None = None
    task_id: str | None = None


class SkillRunner(Protocol):
    """Runs the steps of a scheduled skill (``pai.skills.scheduled`` implements it)."""

    async def run(
        self,
        user_id: str,
        plan: SkillPlan,
        *,
        request_id: str,
        session_id: str,
        call: Callable[[int, SkillStepCall], Awaitable[str | None]],
    ) -> str | None: ...


class ScriptEnd(Protocol):
    """How a run of a script ended."""

    error: str | None
    said: str


class ScriptJobs(Protocol):
    """Runs scheduled scripts (``pai.scheduler.scripts`` implements it)."""

    async def run(
        self,
        run: ScriptRun,
        context: ExecutionContext,
        show: Callable[[str, str, str | None, str], Awaitable[TaskResult]],
        metadata: dict[str, Any],
    ) -> ScriptEnd: ...


class FireJob(BaseModel):
    """Plain snapshot of a due schedule, safe to hand to a background task (no ORM row)."""

    schedule_id: str
    user_id: str
    title: str
    kind: str
    capability: str
    parameters: dict[str, Any]
    device_id: str
    plugin_id: str
    executor_id: str
    approved: bool
    request_id: str
    manual: bool = False  # started by the owner with "Run now", not by the clock
    skill: SkillPlan | None = None  # the action is a skill: its steps run one after another
    script: ScriptRun | None = None  # the action is a script


_CRON_HOUR_FIELD = 1  # minute hour day month weekday


def _is_dst_repeat(cron: str, local_after: datetime, next_at: datetime) -> bool:
    """True when ``next_at`` is the second pass through a wall-clock time at a DST fall-back.

    Only for a cron with a FIXED hour (``30 1 * * *``): it already ran in the first pass, so the
    repeat is skipped. A wildcard hour (``30 * * * *``) legitimately runs in both passes.
    """
    fields = cron.split()
    if len(fields) <= _CRON_HOUR_FIELD or "*" in fields[_CRON_HOUR_FIELD]:
        return False
    return next_at.date() == local_after.date() and next_at.utcoffset() != local_after.utcoffset()


class SchedulerService:
    """Async loop that turns due ScheduleModel rows into Tasks."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        task_manager: TaskManager,
        executor: ExecutorManager,
        device_manager: DeviceManager,
        tick_seconds: int = 15,
        device_executor_name: str = "device_executor",
        push_service: PushService | None = None,
        validator: ScheduleValidator | None = None,
        audit_logger: Any | None = None,
    ) -> None:
        self.validator = validator
        self.audit_logger = audit_logger
        self._bg: set[asyncio.Task[Any]] = set()
        self.session_factory = session_factory
        self.task_manager = task_manager
        self.executor = executor
        self.device_manager = device_manager
        self.push_service = push_service
        self.tick_seconds = tick_seconds
        self.device_executor_name = device_executor_name
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._last_undeliverable: dict[str, str] = {}
        self.skill_runner: SkillRunner | None = None  # wired in app_context
        self.script_runner: ScriptJobs | None = None  # wired in app_context
        self._script_running: set[str] = set()  # schedule ids whose script is still going
        self.notifier: Notifier | None = None  # wired in app_context: tells the user how a scheduled skill ended
        self._manual_running: set[str] = set()  # schedule ids with a "Run now" in flight

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="scheduler")
        logger.info("SchedulerService started (tick=%ss)", self.tick_seconds)

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001 - stopping: the loop's own failure was already logged
                logger.debug("Scheduler loop ended with %r while stopping", exc)
            self._task = None
        for t in list(self._bg):
            t.cancel()
        await asyncio.gather(*self._bg, return_exceptions=True)
        logger.info("SchedulerService stopped")

    # ------------------------------------------------------------------
    # Loop
    # ------------------------------------------------------------------

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception:
                logger.exception("Scheduler tick failed")
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=self.tick_seconds,
                )
            except TimeoutError:
                pass

    async def _tick(self) -> None:
        now = datetime.now(UTC)
        async with self.session_factory() as session:
            repo = ScheduleRepository(session)
            due = await repo.find_due(now)
            if not due:
                return

            for sched in due:
                try:
                    await self._fire(sched, repo, now)
                except Exception:
                    logger.exception(
                        "Failed to fire schedule %s",
                        sched.id,
                    )
            await session.commit()

    # ------------------------------------------------------------------
    # Fire
    # ------------------------------------------------------------------

    async def _fire(
        self,
        sched: ScheduleModel,
        repo: ScheduleRepository,
        now: datetime,
    ) -> None:
        """Apply the misfire policy, then dispatch.

        ``next_fire_at`` is persisted, so after downtime every missed schedule is simply "due" on
        the first tick. How late it may still run is decided here:

        * ``misfire_grace_seconds`` (None = no limit): a run later than this is MISSED, not run.
        * ``catch_up="once"`` / ``"none"``: one run now (if within grace), then back on cadence.
        * ``catch_up="all"``: every occurrence that fell within the grace window is replayed
          oldest-first (at most ``MAX_REPLAY_PER_TICK`` per tick); older ones are recorded as missed.
        """
        grace = sched.misfire_grace_seconds
        late = (now - _utc(sched.next_fire_at)).total_seconds() if sched.next_fire_at else 0.0

        if sched.catch_up == "all" and sched.kind != "one_shot":
            if late > 0:
                await self._replay_missed(sched, repo, now)
                return
        elif grace is not None and late > grace:
            await self._skip_missed(sched, repo, now, f"{int(late)}s late (grace {grace}s)")
            return
        await self._dispatch(sched, repo, now)

    async def _dispatch(
        self, sched: ScheduleModel, repo: ScheduleRepository, now: datetime, due_at: datetime | None = None
    ) -> None:
        if sched.capability == REMINDER_CAPABILITY:
            await self._fire_reminder(sched, repo, now, due_at)  # the classic reminder, as before
        else:
            await self._fire_action(sched, repo, now, due_at)  # a plugin/server/builtin action

    async def _skip_missed(self, sched: ScheduleModel, repo: ScheduleRepository, now: datetime, detail: str) -> None:
        """Too late to run: say so (status, audit) and move on to the next occurrence after now."""
        logger.warning("Schedule %s missed its fire time: %s", sched.id, detail)
        await self._record(sched, repo, now, "missed", error=f"missed: {detail}"[:500])
        await self._advance(sched, repo, now)

    def _plan_replay(
        self,
        sched: ScheduleModel,
        now: datetime,
    ) -> tuple[int, bool, list[datetime]]:
        """Split the occurrences in [next_fire_at, now] into (stale_count, stale_truncated, fresh)."""
        first = _utc(sched.next_fire_at)
        grace = sched.misfire_grace_seconds
        cutoff = now - timedelta(seconds=grace) if grace is not None else None
        stale, truncated, fresh = 0, False, []
        cur: datetime | None = first
        step = timedelta(seconds=sched.interval_seconds or 3600) if sched.kind == "interval" else None

        def advance(t: datetime) -> datetime | None:
            return t + step if step else self._next_fire_at(sched, t)

        scanned = 0
        while cur is not None and cur <= now:
            if cutoff is not None and cur < cutoff:
                if scanned >= _MAX_SCAN:  # a very long outage: jump straight to the window
                    truncated = True
                    if step:
                        cur += step * math.ceil((cutoff - cur) / step)  # first run >= cutoff
                    else:
                        cur = self._next_fire_at(sched, cutoff - timedelta(microseconds=1))
                    scanned = 0
                    continue
                stale += 1
                scanned += 1
            else:
                fresh.append(cur)
                if len(fresh) >= MAX_REPLAY_PER_TICK:
                    break
            cur = advance(cur)
        return stale, truncated, fresh

    async def _replay_missed(self, sched: ScheduleModel, repo: ScheduleRepository, now: datetime) -> None:
        stale, truncated, fresh = self._plan_replay(sched, now)
        if stale:
            n = f"{stale}+" if truncated else str(stale)
            logger.warning("Schedule %s: %s missed run(s) are older than the grace window", sched.id, n)
            await self._record(
                sched,
                repo,
                now,
                "missed",
                error=f"missed: {n} run(s) older than the {sched.misfire_grace_seconds}s grace window",
            )
        if not fresh:
            await self._advance(sched, repo, now)  # nothing worth running: jump past now
            return
        logger.info("Schedule %s: replaying %d missed run(s)", sched.id, len(fresh))
        for occ in fresh:
            marker = sched.next_fire_at = occ  # "first run not yet handled"
            await self._dispatch(sched, repo, now, due_at=occ)
            if sched.next_fire_at is marker:  # not advanced (e.g. device offline): retry next tick
                break

    async def _fire_reminder(
        self,
        sched: ScheduleModel,
        repo: ScheduleRepository,
        now: datetime,
        due_at: datetime | None = None,
    ) -> None:
        target_device = await self._resolve_device(sched)
        if target_device is None:
            await self._handle_undeliverable(sched, repo, now, reason="no_device", due_at=due_at)
            return

        is_notification = sched.capability == "system.notifications.show"
        device_online = False
        try:
            device_online = await self.device_manager.is_connected(target_device)
        except Exception:  # noqa: BLE001 - unknown presence means offline
            device_online = False

        has_push = is_notification and await self._has_push(target_device)

        # Decide delivery channel before creating a Task so we never
        # leave orphaned CREATED tasks in history.
        if is_notification and has_push:
            delivery = "push"
        elif device_online:
            delivery = "ws"
        else:
            await self._handle_undeliverable(
                sched,
                repo,
                now,
                reason="device_offline_no_push",
                due_at=due_at,
            )
            return

        logger.info(
            "Firing schedule %s (%s) on %s via %s",
            sched.id,
            sched.title,
            target_device,
            delivery,
        )

        # 1. Create the task from a TaskSpec (the title is the task's name). submit() below
        #    moves it from CREATED to INITIALIZED, so nothing else is needed here.
        spec = TaskSpec(
            id=f"schedule_{sched.id}",
            name=sched.title,
            input=sched.body or sched.title,
            type=TaskType.ONE_SHOT,
            capability=sched.capability,
            parameters={
                # Merge any preset parameters, then stamp the reminder
                # text so system.notifications.show picks it up.
                **(sched.parameters or {}),
                "title": sched.title,
                "body": sched.body or "",
            },
            timeout=60.0,  # generous for slow devices
            retry_count=1,
        )
        try:
            task = await self.task_manager.create_task(
                spec,
                user_id=sched.user_id,
                session_id=f"schedule:{sched.id}",  # ScheduleModel has no session of its own
                executor_id=self.device_executor_name,
                device_id=target_device,
                source=TaskSource.SCHEDULED,
                metadata={
                    "source": "scheduler",
                    "schedule_id": sched.id,
                    "schedule_kind": sched.kind,
                },
                # One key per firing: a device that already showed this reminder
                # can de-duplicate a retry / recovery re-send.
                idempotency_key=f"schedule:{sched.id}:{(due_at or now).isoformat()}",
            )
        except Exception:
            logger.exception(
                "Schedule %s: task creation failed",
                sched.id,
            )
            await self._record(sched, repo, now, "failed", error="could not create the reminder task")
            await self._advance(sched, repo, now, due_at)
            return

        # 3. Queue + run it. wait=False so the scheduler loop doesn't block
        #    on slow devices. Failures flow back as task.failed events.
        if delivery == "push":
            await self._deliver_push(sched, task, target_device)
        else:
            try:
                await self.task_manager.submit(task.id, wait=False)
            except Exception as exc:  # noqa: BLE001 - a failed submit is logged; the schedule goes on
                logger.warning("Schedule %s: submit failed: %s", sched.id, exc)

        await self._record(sched, repo, now, "ok", task_id=task.id)
        await self._advance(sched, repo, now, due_at)

    # ------------------------------------------------------------------
    # Scheduled ACTIONS (plugin / server / built-in capabilities)
    # ------------------------------------------------------------------

    async def _fire_action(
        self,
        sched: ScheduleModel,
        repo: ScheduleRepository,
        now: datetime,
        due_at: datetime | None = None,
    ) -> None:
        """Run a scheduled action — unattended, so every safety check is re-done NOW:

        1. the capability/device are re-resolved against the live index;
        2. an offline device is never "woken" with a queued action (catch_up policy applies);
        3. the real authorization pipeline is dry-run as a SCHEDULED run: blocked => denied;
           needs approval => runs only under a valid standing consent, else it is skipped and
           the user is told;
        4. the run goes through TaskManager.run (real task, real authorization + token) with
           ``Origin.SCHEDULED``; ``pre_approved`` only ever resolves APPROVAL_REQUIRED.
        """
        if sched.id in self._script_running:
            logger.info("Schedule %s: its last run is still going, this one is skipped", sched.id)
            await self._advance(sched, repo, now, due_at)
            return
        if self.validator is None:
            await self._record(sched, repo, now, "failed", error="scheduler is not set up for actions")
            await self._advance(sched, repo, now, due_at)
            return
        try:
            ft = await self.validator.resolve_for_fire(sched)
        except ScheduleValidationError as exc:
            await self._record(sched, repo, now, "failed", error=str(exc)[:500])
            await self._advance(sched, repo, now, due_at)
            return
        except Exception as exc:
            logger.exception("Schedule %s: could not resolve target", sched.id)
            await self._record(sched, repo, now, "failed", error=f"{type(exc).__name__}: {exc}"[:500])
            await self._advance(sched, repo, now, due_at)
            return

        if ft.requires_device and not await self._device_connected(ft.device_id):
            await self._handle_undeliverable(sched, repo, now, reason="device_offline", due_at=due_at)
            return

        pre = ft.preflight
        # Keep what the Reminders screen shows in step with what the pipeline says today
        # (older schedules were stored before these flags existed).
        sched.requires_consent, sched.risk, sched.executor = pre.requires_consent, pre.risk, ft.executor_id
        if pre.blocked:
            await self._record(sched, repo, now, "denied", error=pre.blocked_reason)
            await self._advance(sched, repo, now, due_at)
            return

        approved = False
        if pre.requires_consent:
            state = consent_mod.evaluate(sched, now)
            if not state.active:
                first_time = sched.last_run_status != "skipped_no_consent"
                await self._record(
                    sched,
                    repo,
                    now,
                    "skipped_no_consent",
                    error=f"needs your approval ({state.reason.value})",
                    plugin_id=ft.plugin_id,
                    device_id=ft.device_id,
                )
                if first_time:  # tell them once, not on every tick
                    await self._notify_user(
                        sched,
                        "Scheduled action needs your approval",
                        f"Scheduled action '{sched.title}' needs your approval. Open Reminders to approve it.",
                    )
                await self._advance(sched, repo, now, due_at)
                return
            approved = True

        job = FireJob(
            schedule_id=sched.id,
            user_id=sched.user_id,
            title=sched.title,
            kind=sched.kind,
            capability=sched.capability,
            parameters=dict(sched.parameters or {}),
            device_id=ft.device_id,
            plugin_id=ft.plugin_id,
            executor_id=ft.executor_id,
            skill=ft.skill,
            script=ft.script,
            approved=approved,
            request_id=f"schedule:{sched.id}:{(due_at or now).isoformat()}",
        )
        logger.info(
            "Firing scheduled action %s (%s) on %s via %s approved=%s",
            sched.id,
            sched.capability,
            ft.device_id,
            ft.executor_id,
            approved,
        )
        if job.script is not None:
            self._script_running.add(sched.id)
        # Background: a slow device must not stall every other due schedule.
        t = asyncio.create_task(self._execute_job(job), name=f"schedule-run:{sched.id}")
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        await self._advance(sched, repo, now, due_at)

    async def _execute_job(self, job: FireJob) -> None:
        try:
            await self._run_job(job)
        finally:
            self._script_running.discard(job.schedule_id)

    async def _run_job(self, job: FireJob) -> None:
        status: LastRunStatus = "ok"
        error: str | None = None
        said: str | None = None  # what a script printed
        task_id: str | None = None
        spec = self._spec(job)
        ctx = ExecutionContext(
            user_id=job.user_id,
            session_id=f"schedule:{job.schedule_id}",
            request_id=job.request_id,
            origin=Origin.SCHEDULED,
            pre_approved=job.approved,  # server-decided, from a valid standing consent
            metadata={"allowed_devices": [job.device_id]},  # the validated, user-owned target
        )
        # A scheduled run has no request to hang its work on: it gets its own trace (the id must be filesystem-safe,
        # so the readable `schedule:<id>:<due>` request id is an attribute).
        with get_tracer().start_trace(
            "scheduler.run",
            trace_id=f"sched_{uuid.uuid4().hex[:24]}",
            attributes={
                "user_id": job.user_id,
                "schedule_id": job.schedule_id,
                "schedule_kind": job.kind,
                "capability": job.capability,
                "device_id": job.device_id,
                "plugin_id": job.plugin_id,
                "executor_id": job.executor_id,
                "request_id": job.request_id,
                "approved": job.approved,
                "origin": "scheduled",
                "manual": job.manual,
            },
        ) as trace:
            try:
                if job.script is not None:
                    error, said = await self._run_script(job, job.script, ctx)
                else:
                    error = await (self._run_skill(job, ctx) if job.skill is not None else self._run_spec(spec, ctx))
                if error is not None:
                    status, error = "failed", error[:500]
            except asyncio.CancelledError:
                raise
            except PermissionError as exc:
                status, error = "denied", str(exc)[:500]
            except TimeoutError:
                status, error = "failed", "timed out"
            except Exception as exc:
                logger.exception("Scheduled run %s failed", job.schedule_id)
                status, error = "failed", f"{type(exc).__name__}: {exc}"[:500]
            trace.set_status("completed" if status == "ok" else "failed")

        try:
            existing = await self.task_manager.find_by_idempotency_key(
                f"{job.request_id}:{spec.id}", user_id=ctx.user_id, session_id=ctx.session_id
            )
            task_id = existing.id if existing else None
        except Exception:  # noqa: BLE001 - no matching task is treated as none
            task_id = None
        now, before = datetime.now(UTC), None
        try:
            async with self.session_factory() as session:
                repo = ScheduleRepository(session)
                before = await repo.get(job.schedule_id)
                last = (before.last_run_status, before.last_run_at) if before is not None else (None, None)
                await repo.record_run(job.schedule_id, status=status, at=now, error=error, task_id=task_id, said=said)
                await session.commit()
            # A script tells the user itself what it found. Only what it printed, or that it failed, nobody saw.
            unseen = job.skill is not None or (job.script is not None and (status != "ok" or bool(said)))
            if unseen and before is not None:
                await self._tell_ended(job, status, now, *last)
        except Exception:
            logger.exception("Could not record outcome of schedule %s", job.schedule_id)
        self._last_undeliverable.pop(job.schedule_id, None)  # ISS-0153: the run got through
        self._audit(
            job.schedule_id,
            job.user_id,
            job.capability,
            status,
            error=error,
            task_id=task_id,
            plugin_id=job.plugin_id,
            device_id=job.device_id,
            manual=job.manual,
        )

    @staticmethod
    def _spec(job: FireJob, step: SkillStepCall | None = None, number: int = 0) -> TaskSpec:
        """The task of a scheduled action, or of one step of a scheduled skill."""
        title = step.title if step else job.title
        return TaskSpec(
            id=f"schedule_{job.schedule_id}" + (f"_{number}" if step else ""),
            name=title,
            input=title,
            type=TaskType.ONE_SHOT,
            capability=step.capability if step else job.capability,
            parameters=step.parameters if step else job.parameters,
            preferred_device=step.device_id if step else job.device_id,
            timeout=60.0,
            metadata={
                "source": "scheduler",
                "schedule_id": job.schedule_id,
                "schedule_kind": job.kind,
                "schedule_run": job.request_id,  # the same for every step of one run: the history shows runs
                **({"manual": True} if job.manual else {}),
            },
        )

    async def _run_spec(self, spec: TaskSpec, ctx: ExecutionContext) -> str | None:
        """Run one task to its end; what went wrong, or None."""
        result = await asyncio.wait_for(
            self.task_manager.run(spec, ctx, wait=True), timeout=spec.timeout + _RUN_GRACE_SECONDS
        )
        return (result.error or "the action failed") if result is not None and not result.success else None

    async def _run_skill(self, job: FireJob, ctx: ExecutionContext) -> str | None:
        """Run a skill's steps, each as its own task with every gate; what went wrong, or None."""
        assert job.skill is not None
        if self.skill_runner is None:
            return "skills are not set up on this server"

        async def call(number: int, step: SkillStepCall) -> str | None:
            where = replace(ctx, metadata={"allowed_devices": [step.device_id]})
            try:
                return await self._run_spec(self._spec(job, step, number), where)
            except TimeoutError:
                return "timed out"
            except PermissionError as exc:
                return str(exc)

        return await self.skill_runner.run(
            job.user_id, job.skill, request_id=job.request_id, session_id=ctx.session_id or "", call=call
        )

    async def _run_script(
        self, job: FireJob, run: ScriptRun, ctx: ExecutionContext
    ) -> tuple[str | None, str | None]:
        """Run a script; what went wrong, or None, and what it printed."""
        if self.script_runner is None:
            return "scripts are not set up on this server", None
        marks = dict(self._spec(job).metadata)

        async def show(title: str, text: str, device: str | None, step: str) -> TaskResult:
            return await self._show(job, title, text, device, step, marks)

        where = replace(ctx, metadata={"allowed_devices": run.devices})
        ended = await asyncio.wait_for(self.script_runner.run(run, where, show, marks), timeout=MAX_SCRIPT_SECONDS)
        return ended.error, ended.said

    async def _show(
        self, job: FireJob, title: str, text: str, device: str | None, step: str, metadata: dict[str, Any]
    ) -> TaskResult:
        """Show what a script has to say, like a reminder: pushed to a phone that can be away, else to a connected device.

        ``device``: the one the script names, ``None`` for any of the user's."""
        note = ScheduleModel(
            id=job.schedule_id,
            user_id=job.user_id,
            target_device_id=device,
            title=title[:_MAX_TITLE_CHARS] or job.title,
            body=text[:_MAX_BODY_CHARS],
        )
        target = device or await self._device_of_the_user(job.user_id)
        pushed = target is not None and await self._has_push(target)
        if target is None or not (pushed or await self._device_connected(target)):
            return TaskResult(task_id=step, success=False, error="no device to show it on", retryable=False)
        task = await self.task_manager.create_task(
            TaskSpec(
                id=f"schedule_{job.schedule_id}_{step}",
                name=note.title,
                input=note.body or note.title,
                type=TaskType.ONE_SHOT,
                capability=REMINDER_CAPABILITY,
                parameters={"title": note.title, "body": note.body},
                timeout=60.0,
                retry_count=1,
            ),
            user_id=job.user_id,
            session_id=f"schedule:{job.schedule_id}",
            executor_id=self.device_executor_name,
            device_id=target,
            source=TaskSource.SCHEDULED,
            metadata=metadata,
            idempotency_key=f"{job.request_id}:{step}",
        )
        if pushed:
            await self._deliver_push(note, task, target)
            failed = (await self.task_manager.get(task.id)).status is TaskStatus.FAILED
        else:
            result = await self.task_manager.submit(task.id, wait=True)
            failed = result is None or not result.success
        return TaskResult(
            task_id=task.id,
            success=not failed,
            output={"sent": not failed},
            error="it could not be shown" if failed else None,
            device_id=target,
        )

    async def _device_of_the_user(self, user_id: str) -> str | None:
        """A device that reaches the user now: a phone before a computer, never a server, which nobody looks at."""
        kinds = {str(one.id): DeviceType(one.device_type) for one in await self.device_manager.list_devices(user_id)}
        for device in sorted(kinds, key=lambda device: kinds[device] is not DeviceType.PHONE):
            if kinds[device] is DeviceType.SERVER:
                continue
            if await self._has_push(device) or await self._device_connected(device):
                return device
        return None

    async def _has_push(self, device_id: str) -> bool:
        """Whether a notification can be pushed to a device, also when it is not connected."""
        if not (self.push_service and self.push_service.enabled):
            return False
        async with self.session_factory() as session:
            return bool(await PushTokenRepository(session).get_for_device(device_id))

    async def _tell_ended(
        self, job: FireJob, status: LastRunStatus, now: datetime, last_status: str | None, last_at: datetime | None
    ) -> None:
        """Tell the user how a scheduled skill or script ended: nobody watched it. The text is fixed; a step's own error
        and what a script printed (which can quote a device or a page) stay in the history. Never raises."""
        if self.notifier is None:
            return
        if status == last_status and last_at is not None and now - _utc(last_at) < QUIET_REPEAT:
            return
        done = status == "ok"
        body = "Finished. The results are in its history." if done else "It did not finish. Its history says why."
        data = {"type": "schedule", "schedule_id": job.schedule_id, "event": "finished" if done else "failed"}
        try:
            await self.notifier.notify(job.user_id, job.title, body, data)
        except Exception:
            logger.exception("Schedule %s: could not tell the user how it ended", job.schedule_id)

    async def _device_connected(self, device_id: str) -> bool:
        try:
            return bool(await self.device_manager.is_connected(device_id))
        except Exception:  # noqa: BLE001 - unknown presence means offline
            return False

    async def _notify_user(self, sched: ScheduleModel, title: str, body: str) -> None:
        """Tell the user something about a schedule: push first, else the device over WS
        (through the normal reminder-task path). Never raises."""
        try:
            device = await self._resolve_device(sched)
            if device is None:
                return
            if self.push_service and self.push_service.enabled:
                async with self.session_factory() as ps:
                    tokens = await PushTokenRepository(ps).get_for_device(device)
                if (
                    tokens
                    and await self.push_service.send(
                        tokens=tokens,
                        title=title,
                        body=body,
                        data={"type": "schedule_needs_approval", "schedule_id": sched.id},
                    )
                    > 0
                ):
                    return
            if await self._device_connected(device):
                spec = TaskSpec(
                    id=f"schedule_notice_{sched.id}",
                    name=title,
                    input=body,
                    type=TaskType.ONE_SHOT,
                    capability=REMINDER_CAPABILITY,
                    parameters={"title": title, "body": body},
                    timeout=60.0,
                    retry_count=0,
                )
                task = await self.task_manager.create_task(
                    spec,
                    user_id=sched.user_id,
                    session_id=f"schedule:{sched.id}",
                    executor_id=self.device_executor_name,
                    device_id=device,
                    source=TaskSource.SCHEDULED,
                    metadata={"source": "scheduler", "schedule_id": sched.id, "notice": True},
                )
                await self.task_manager.submit(task.id, wait=False)
        except Exception:
            logger.exception("Schedule %s: could not notify the user", sched.id)

    # ------------------------------------------------------------------
    # Recording + audit
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # "Run now" (the owner asks for one run outside the timetable)
    # ------------------------------------------------------------------

    async def run_now(self, sched: ScheduleModel, repo: ScheduleRepository) -> ManualRunResult:
        """Run ``sched`` once now, through the same checks as a timed run, without moving its timetable.

        The run is still a SCHEDULED run (``Origin.SCHEDULED``): an action that needs approval runs only under the
        schedule's valid standing consent, exactly as when the clock fires it; without one nothing runs and the
        answer is ``needs_approval`` (the owner approves it on the schedule first). A device that is not connected
        is never queued for later. ``next_fire_at`` is not changed; the outcome is recorded like a timed run and the
        run's task carries ``manual: true``.
        """
        if sched.id in self._manual_running | self._script_running:
            return ManualRunResult(outcome=ManualRunOutcome.ALREADY_RUNNING, detail="It is already running.")
        now = datetime.now(UTC)
        request_id = f"schedule:{sched.id}:manual:{now.isoformat()}"
        if sched.capability == REMINDER_CAPABILITY:
            return await self._run_reminder_now(sched, repo, now, request_id)
        if self.validator is None:
            return ManualRunResult(outcome=ManualRunOutcome.UNAVAILABLE, detail="Scheduled actions are not set up.")
        try:
            ft = await self.validator.resolve_for_fire(sched)
        except ScheduleValidationError as exc:
            await self._record(sched, repo, now, "failed", error=str(exc)[:500])
            return ManualRunResult(outcome=ManualRunOutcome.UNAVAILABLE, detail=str(exc)[:500])
        if ft.requires_device and not await self._device_connected(ft.device_id):
            return ManualRunResult(outcome=ManualRunOutcome.DEVICE_OFFLINE, detail="The device is not connected.")
        pre = ft.preflight
        sched.requires_consent, sched.risk, sched.executor = pre.requires_consent, pre.risk, ft.executor_id
        if pre.blocked:
            await self._record(sched, repo, now, "denied", error=pre.blocked_reason)
            return ManualRunResult(outcome=ManualRunOutcome.DENIED, detail=pre.blocked_reason or "Not allowed.")
        approved = False
        if pre.requires_consent:
            if not consent_mod.evaluate(sched, now).active:
                return ManualRunResult(
                    outcome=ManualRunOutcome.NEEDS_APPROVAL,
                    detail="Approve this automation to run on its own first.",
                )
            approved = True
        job = FireJob(
            schedule_id=sched.id,
            user_id=sched.user_id,
            title=sched.title,
            kind=sched.kind,
            capability=sched.capability,
            parameters=dict(sched.parameters or {}),
            device_id=ft.device_id,
            plugin_id=ft.plugin_id,
            executor_id=ft.executor_id,
            skill=ft.skill,
            script=ft.script,
            approved=approved,
            request_id=request_id,
            manual=True,
        )
        logger.info("Run now: scheduled action %s (%s) on %s", sched.id, sched.capability, ft.device_id)
        self._manual_running.add(sched.id)
        if job.script is not None:
            self._script_running.add(sched.id)
        t = asyncio.create_task(self._execute_manual(job), name=f"schedule-run-now:{sched.id}")
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return ManualRunResult(outcome=ManualRunOutcome.STARTED, request_id=request_id)

    async def _execute_manual(self, job: FireJob) -> None:
        """A "Run now" job; the schedule can be run now again once it ended, however it ended."""
        try:
            await self._execute_job(job)
        finally:
            self._manual_running.discard(job.schedule_id)

    async def _run_reminder_now(
        self, sched: ScheduleModel, repo: ScheduleRepository, now: datetime, request_id: str
    ) -> ManualRunResult:
        """A reminder shown now on its device (a connected device only; push is for the timetable)."""
        target_device = await self._resolve_device(sched)
        if target_device is None or not await self._device_connected(target_device):
            return ManualRunResult(outcome=ManualRunOutcome.DEVICE_OFFLINE, detail="The device is not connected.")
        spec = TaskSpec(
            id=f"schedule_{sched.id}",
            name=sched.title,
            input=sched.body or sched.title,
            type=TaskType.ONE_SHOT,
            capability=sched.capability,
            parameters={**(sched.parameters or {}), "title": sched.title, "body": sched.body or ""},
            timeout=60.0,
            retry_count=1,
        )
        try:
            task = await self.task_manager.create_task(
                spec,
                user_id=sched.user_id,
                session_id=f"schedule:{sched.id}",
                executor_id=self.device_executor_name,
                device_id=target_device,
                source=TaskSource.SCHEDULED,
                metadata={"source": "scheduler", "schedule_id": sched.id, "schedule_kind": sched.kind, "manual": True},
                idempotency_key=request_id,
            )
            await self.task_manager.submit(task.id, wait=False)
        except Exception as exc:
            logger.exception("Run now: reminder %s could not start", sched.id)
            await self._record(sched, repo, now, "failed", error=f"{type(exc).__name__}: {exc}"[:500])
            return ManualRunResult(outcome=ManualRunOutcome.UNAVAILABLE, detail="The reminder could not start.")
        await self._record(sched, repo, now, "ok", task_id=task.id)
        return ManualRunResult(outcome=ManualRunOutcome.STARTED, request_id=request_id, task_id=task.id)

    async def _record(
        self,
        sched: ScheduleModel,
        repo: ScheduleRepository,
        now: datetime,
        status: LastRunStatus,
        *,
        error: str | None = None,
        task_id: str | None = None,
        plugin_id: str | None = None,
        device_id: str | None = None,
    ) -> None:
        await repo.record_run(sched.id, status=status, at=now, error=error, task_id=task_id)
        if status != "device_offline":
            self._last_undeliverable.pop(sched.id, None)  # ISS-0153: a later outage is announced again
        self._audit(
            sched.id,
            sched.user_id,
            sched.capability,
            status,
            error=error,
            task_id=task_id,
            plugin_id=plugin_id,
            device_id=device_id or sched.target_device_id,
        )

    def _audit(
        self,
        schedule_id: str,
        user_id: str,
        capability: str,
        status: str,
        *,
        error: str | None,
        task_id: str | None,
        plugin_id: str | None = None,
        device_id: str | None = None,
        manual: bool = False,
    ) -> None:
        """Every firing decision (ran / skipped / denied / failed) goes to the security audit log."""
        logger.info("schedule %s fired: %s (%s)", schedule_id, status, error or "")
        if self.audit_logger is None:
            return
        try:
            self.audit_logger.record(
                _AUDIT_FOR_STATUS[status],
                user_id=user_id,
                plugin_id=plugin_id,
                capability=capability,
                allowed=status == "ok",
                reason=error or status,
                device_id=device_id,
                task_id=task_id,
                metadata={"schedule_id": schedule_id, **({"manual": True} if manual else {})},
            )
        except Exception:
            logger.exception("audit write failed for schedule %s", schedule_id)

    async def _deliver_push(self, sched: ScheduleModel, task: Task, target_device: str) -> None:
        """Try push, fall back to WS, fail only if both are unavailable."""
        push_enabled = bool(self.push_service and self.push_service.enabled)
        had_tokens = False

        # ---- 1. Try push (send only — don't mutate task state here) ----
        sent = 0
        if push_enabled:
            try:
                async with self.session_factory() as ps:
                    tokens = await PushTokenRepository(ps).get_for_device(
                        target_device,
                    )
                had_tokens = bool(tokens)

                if tokens:
                    sent = await self.push_service.send(
                        tokens=tokens,
                        title=sched.title,
                        body=sched.body or "",
                        data={
                            "type": "schedule_reminder",
                            "schedule_id": sched.id,
                            "task_id": task.id,
                        },
                    )
                    logger.info(
                        "Schedule %s: push sent to %d/%d tokens",
                        sched.id,
                        sent,
                        len(tokens),
                    )
            except Exception:
                logger.exception("Schedule %s: push send threw", sched.id)
                sent = 0

        # ---- 2. Commit task state — either via-push or via-WS ----
        if sent > 0:
            try:
                await self.task_manager.complete_via_push(
                    task.id,
                    payload={"delivered_via": "push", "recipients": sent},
                )
                return
            except Exception:
                # Task is now in an intermediate state — do NOT try to
                # submit it, it will race. Mark failed directly.
                logger.exception(
                    "Schedule %s: complete_via_push failed after send",
                    sched.id,
                )
                await self.task_manager.fail_undelivered(
                    task.id,
                    "push delivered but local state update failed",
                    extra={
                        "push_enabled": push_enabled,
                        "had_tokens": had_tokens,
                        "sent": sent,
                        "schedule_id": sched.id,
                    },
                )
                return

        # ---- 3. WS fallback ----
        try:
            await self.task_manager.submit(task.id, wait=False)
            logger.info("Schedule %s: dispatched via WS fallback", sched.id)
            return
        except Exception as exc:  # noqa: BLE001 - falls back to the next channel
            logger.warning(
                "Schedule %s: WS fallback also failed: %s",
                sched.id,
                exc,
            )

        # ---- 4. Both channels dead ----
        await self.task_manager.fail_undelivered(
            task.id,
            "no delivery channel available",
            extra={
                "push_enabled": push_enabled,
                "had_tokens": had_tokens,
                "sent": sent,
                "schedule_id": sched.id,
            },
        )

    async def _handle_undeliverable(
        self, sched: ScheduleModel, repo: ScheduleRepository, now: datetime, reason: str, due_at: datetime | None = None
    ) -> None:
        if self._last_undeliverable.get(sched.id) != reason:
            logger.warning(
                "Schedule %s undeliverable (%s) — catch_up=%s",
                sched.id,
                reason,
                sched.catch_up,
            )
            self._last_undeliverable[sched.id] = reason
            await self._record(sched, repo, now, "device_offline", error=reason)
        else:
            logger.debug(
                "Schedule %s still undeliverable (%s)",
                sched.id,
                reason,
            )
        if sched.catch_up == "none":
            await self._advance(sched, repo, now, due_at)

    async def _advance(
        self, sched: ScheduleModel, repo: ScheduleRepository, now: datetime, due_at: datetime | None = None
    ) -> None:
        """Move to the next occurrence after ``due_at`` (a replayed run) or after ``now``."""
        next_at = self._next_fire_at(sched, due_at or now)
        if sched.kind == "interval":
            if due_at is not None:
                next_at = due_at + timedelta(seconds=sched.interval_seconds or 3600)  # replay: one step at a time
            else:
                next_at = self._interval_next(sched, _utc(sched.next_fire_at) if sched.next_fire_at else None, now)
        await repo.mark_fired(sched.id, fired_at=now, next_fire_at=next_at)
        sched.last_fired_at, sched.next_fire_at = now, next_at  # keep the loaded row in step
        if next_at is None:
            sched.enabled = False

    @staticmethod
    def _interval_next(sched: ScheduleModel, due: datetime | None, now: datetime) -> datetime:
        """Next run of an interval schedule, anchored on the run's due time (ISS-0143).

        Anchoring on ``now`` made every run late by up to one tick (a 70 s interval fired every 75 s).
        When the schedule is more than one interval behind (a catch-up run), skip to the first
        occurrence after ``now`` on the original cadence.
        """
        step = timedelta(seconds=sched.interval_seconds or 3600)
        if due is None:
            return now + step
        nxt = due + step
        if nxt <= now:
            nxt += step * (math.floor((now - nxt) / step) + 1)
        return nxt

    async def _resolve_device(self, sched: ScheduleModel) -> str | None:
        if sched.target_device_id:
            return sched.target_device_id  # trust the target, check connectivity later
        try:
            devices = await self.device_manager.list_devices(sched.user_id)
        except Exception:  # noqa: BLE001 - no device found means none
            return None
        # prefer a connected device, but fall back to any device the user owns
        fallback: str | None = None
        for d in devices:
            dev_id = getattr(d, "id", None)
            if not dev_id:
                continue
            fallback = fallback or dev_id
            if await self.device_manager.is_connected(dev_id):
                return dev_id
        return fallback

    # ------------------------------------------------------------------
    # Time math
    # ------------------------------------------------------------------

    def _next_fire_at(
        self,
        sched: ScheduleModel,
        after: datetime,
    ) -> datetime | None:
        if sched.kind == "one_shot":
            return None  # fires once, then disabled
        if sched.kind == "interval":
            secs = sched.interval_seconds or 3600
            return after + timedelta(seconds=secs)
        if sched.kind == "cron" and sched.cron:
            tz = ZoneInfo(sched.timezone or "UTC")
            local_after = after.astimezone(tz)
            itr = croniter(sched.cron, local_after)
            next_at: datetime = itr.get_next(datetime)
            if _is_dst_repeat(sched.cron, local_after, next_at):
                next_at = itr.get_next(datetime)  # ISS-0144: do not run the same wall-clock time twice
            return next_at.astimezone(UTC)
        return None

    def compute_initial_next(self, sched: ScheduleModel) -> datetime | None:
        """Called once at creation time."""
        now = datetime.now(UTC)
        if sched.kind == "one_shot":
            return sched.fire_at
        if sched.kind == "interval":
            secs = sched.interval_seconds or 3600
            return now + timedelta(seconds=secs)
        if sched.kind == "cron" and sched.cron:
            tz = ZoneInfo(sched.timezone or "UTC")
            itr = croniter(sched.cron, now.astimezone(tz))
            next_at: datetime = itr.get_next(datetime)
            return next_at.astimezone(UTC)
        return None
