"""Task, schedule and result models shared by the task manager, storage and API."""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pai.common.enums.permission import Origin
from pai.common.task_controls import CancelMode, CancelOutcomeKind, TaskControls
from pai.security.authorization.context import ScopeContext
from pai.security.consent.models import ConfirmationInfo
from pai.storage.models import ScheduleModel

ScheduleKind = Literal["one_shot", "cron", "interval"]
CatchUp = Literal["none", "once", "all"]
LastRunStatus = Literal["ok", "skipped_no_consent", "denied", "failed", "device_offline", "missed"]


def utc_now() -> datetime:
    return datetime.now(UTC)


def _json_safe(value: Any) -> Any:
    """Recursively convert datetimes (and other non-JSON types) to strings."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


# ---------------------------------------------------------------------
# Pydantic
# ---------------------------------------------------------------------


class ScheduleBase(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    body: str | None = None
    kind: ScheduleKind
    fire_at: datetime | None = None
    cron: str | None = None
    interval_seconds: int | None = Field(default=None, ge=10)
    timezone: str = "UTC"
    capability: str = "system.notifications.show"
    parameters: dict[str, Any] = Field(default_factory=dict)
    catch_up: CatchUp = "once"
    misfire_grace_seconds: int | None = Field(default=None, ge=0)  # None = a missed fire never expires
    target_device_id: str | None = None

    @field_validator("timezone")
    @classmethod
    def _tz_valid(cls, v: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(v)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {v}") from exc
        return v

    def model_post_init(self, __context: Any) -> None:
        if self.kind == "one_shot" and self.fire_at is None:
            raise ValueError("one_shot requires fire_at")
        if self.kind == "cron" and not self.cron:
            raise ValueError("cron requires cron expression")
        if self.kind == "interval" and not self.interval_seconds:
            raise ValueError("interval requires interval_seconds")


class ScheduleCreate(ScheduleBase):
    pass


class ScheduleUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    body: str | None = None
    kind: ScheduleKind | None = None
    fire_at: datetime | None = None
    cron: str | None = None
    interval_seconds: int | None = Field(default=None, ge=10)
    timezone: str | None = None
    capability: str | None = None
    parameters: dict[str, Any] | None = None
    catch_up: CatchUp | None = None
    misfire_grace_seconds: int | None = Field(default=None, ge=0)
    target_device_id: str | None = None
    enabled: bool | None = None


class ConsentRequest(BaseModel):
    """Body of POST /schedules/{id}/consent."""

    days: int = Field(default=30, ge=1, le=90)


class ConsentOut(BaseModel):
    active: bool = False
    granted_at: str | None = None
    expires_at: str | None = None


class ScheduleOut(BaseModel):
    id: str
    user_id: str
    target_device_id: str | None
    title: str
    body: str | None
    kind: str
    fire_at: str | None
    cron: str | None
    interval_seconds: int | None
    timezone: str
    capability: str
    parameters: dict[str, Any]
    catch_up: str
    misfire_grace_seconds: int | None = None
    enabled: bool
    last_fired_at: str | None
    next_fire_at: str | None
    created_at: str
    updated_at: str
    # --- scheduled plugin calls ---
    requires_consent: bool = False
    consent: ConsentOut = Field(default_factory=ConsentOut)
    last_run_at: str | None = None
    last_run_status: LastRunStatus | None = None
    last_run_error: str | None = None
    last_run_said: str | None = None  # what a scheduled script printed: data, it can quote a file or a page
    last_task_id: str | None = None  # lets the UI link a run to the Tasks screen
    risk: str = "low"
    executor: str | None = None

    @classmethod
    def from_row(cls, row: ScheduleModel) -> ScheduleOut:
        def iso(v: datetime | None) -> str | None:
            if v is None:
                return None
            # SQLAlchemy `DateTime(timezone=True)` gives back tz-aware
            # datetimes on most backends, but sqlite (and some Postgres
            # configs) return naive. Treat naive as UTC — that's how we
            # wrote it — and re-attach the tzinfo so isoformat() includes
            # the offset.
            if v.tzinfo is None:
                v = v.replace(tzinfo=UTC)
            return v.isoformat()

        from pai.planning.script.scheduled import SCRIPT_RUN, readable  # lazy: keeps the import graph acyclic
        from pai.scheduler.consent import evaluate

        state = evaluate(row)
        return cls(
            id=row.id,
            user_id=row.user_id,
            target_device_id=row.target_device_id,
            title=row.title,
            body=row.body,
            kind=row.kind,
            fire_at=iso(row.fire_at),
            cron=row.cron,
            interval_seconds=row.interval_seconds,
            timezone=row.timezone,
            capability=row.capability,
            parameters=readable(row.parameters or {}) if row.capability == SCRIPT_RUN else row.parameters or {},
            catch_up=row.catch_up,
            misfire_grace_seconds=row.misfire_grace_seconds,
            enabled=row.enabled,
            last_fired_at=iso(row.last_fired_at),
            next_fire_at=iso(row.next_fire_at),
            created_at=iso(row.created_at),
            updated_at=iso(row.updated_at),
            requires_consent=bool(row.requires_consent),
            consent=ConsentOut(**state.model_dump(include={"active", "granted_at", "expires_at"})),
            last_run_at=iso(row.last_run_at),
            last_run_status=row.last_run_status,
            last_run_error=row.last_run_error,
            last_run_said=row.last_run_said,
            last_task_id=row.last_task_id,
            risk=row.risk or "low",
            executor=row.executor,
        )


class TaskStatus(StrEnum):
    CREATED = "created"
    INITIALIZED = "initialized"
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    RETRYING = "retrying"
    PENDING = "pending"


# Defined in pai.common.enums.task (shared with the manifest models); re-exported here.
from pai.common.enums.task import TaskType  # noqa: E402


class TaskPriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    CRITICAL = "critical"


class TaskSource(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"
    PLUGIN = "plugin"
    SCHEDULED = "scheduled"


#: the error of a task the user stopped; plans show such a step as cancelled, not failed
TASK_CANCELLED = "Task cancelled"
#: the reason stored with (and traced for) a task whose approval the user refused
CONFIRMATION_DENIED = "User denied confirmation"


class TaskResult(BaseModel):
    """
    Result produced by an executor.

    Executors operate devices/resources.
    TaskResult stores the normalized outcome of that execution.
    """

    task_id: str

    model_config = ConfigDict(extra="allow")

    success: bool = False
    output: Any = None
    error: str | None = None
    # False for failures that can never succeed on a retry (e.g. the capability does not
    # exist). The task manager then fails the task at once instead of backing off and retrying.
    retryable: bool = True
    # Why it failed (``pai.tasks.failure.FailureClass``), set when the task manager has judged it.
    failure_class: str | None = None

    executor_id: str | None = None
    device_id: str | None = None

    started_at: datetime | None = None
    completed_at: datetime | None = None

    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def get_task_timeout(task: Task) -> float:
    """
    Determine the timeout for a task based on its type.
    """
    if task.type == TaskType.LONG_RUNNING:
        return float("inf")  # No timeout for long-running tasks
    elif task.type == TaskType.STREAM:
        return float("inf")  # No timeout for streaming tasks
    else:
        return task.timeout  # Use the specified timeout for one-shot tasks


class TaskRetryPolicy(BaseModel):
    """How failed tasks are retried (exponential backoff, capped)."""

    default_max_retries: int = 3  # applied when the plan doesn't say
    base_delay_seconds: float = 2.0
    max_delay_seconds: float = 60.0
    # Spread of the wait (+/- this fraction): many tasks failing together (a service blip, a rate limit) must not
    # all retry in the same instant. 0 = exact exponential delays.
    jitter: float = 0.2

    def delay_for(self, attempt: int, factor: float = 1.0) -> float:
        """Seconds to wait before retry number ``attempt`` (1-based). ``factor`` stretches it (a rate limit waits
        longer); the result is never above ``max_delay_seconds * max(factor, 1)`` nor below 0."""
        cap = self.max_delay_seconds * max(factor, 1.0)
        delay = min(cap, self.base_delay_seconds * (2 ** max(0, attempt - 1)) * max(factor, 0.0))
        if self.jitter > 0:
            delay *= 1 + random.uniform(-self.jitter, self.jitter)
        return min(max(delay, 0.0), cap)  # jitter never pushes a wait past the cap


class RetryInfo(BaseModel):
    """The ``retry`` field of a serialized task: set while it waits for its next attempt."""

    attempt: int  # the attempt about to start (1 = first retry)
    max_attempts: int  # retry budget
    next_retry_at: datetime | None = None  # UTC; null while paused (the attempt is held)
    delay_seconds: float = 0.0
    last_error: str | None = None


class TaskRetryingEvent(BaseModel):
    """Realtime payload: a failed attempt is being retried (not a final failure)."""

    task_id: str
    user_id: str | None = None
    session_id: str | None = None
    attempt: int
    max_attempts: int
    delay_seconds: float = 0.0
    error: str | None = None


class TaskStreamEvent(BaseModel):
    """Realtime payload for a streaming task's start / frame / end."""

    task_id: str
    user_id: str | None = None
    session_id: str | None = None
    kind: Literal["start", "frame", "end"]
    sequence: int | None = None
    data: Any = None


class TaskAuthorization(BaseModel):
    """Everything needed to (re-)authorize a task and prove it was authorized."""

    required: bool = False  # executor must be handed valid tokens
    # Trusted-server-only: a valid standing consent already approved this run (scheduled
    # actions). Excluded from persistence so a task recovered after a restart is re-checked.
    pre_approved: bool = Field(default=False, exclude=True)
    pending: bool = False  # authorize() returned APPROVAL_REQUIRED
    tokens: list[str] = Field(default_factory=list, exclude=True)
    # The standing grant (session / always) that approved this run, if any (counted once).
    grant_id: str | None = None

    # Trusted facts replayed on re-authorization.
    agent_id: str | None = None
    origin: Origin = Origin.AGENT_AUTONOMOUS
    source_device_id: str | None = None
    scope: ScopeContext = Field(default_factory=ScopeContext)


class TaskPhase(StrEnum):
    """Where a task is relative to the device/plugin call — what decides which controls are real."""

    PENDING = "pending"  # created / initialized / queued: nothing has started
    STARTING = "starting"  # running its pre-flight (authorization, confirmation): not dispatched
    BACKOFF = "backoff"  # waiting to retry: the previous attempt is over
    DISPATCHED = "dispatched"  # handed to the executor/device: the call is in flight
    FINISHED = "finished"  # completed / failed for good / cancelled


class ControlDecision(BaseModel):
    """Whether a control (pause / resume / cancel) is available, and if not, why."""

    allowed: bool
    code: str | None = None  # "control_not_supported" | "invalid_state"
    reason: str | None = None


_ALLOW = ControlDecision(allowed=True)


def _deny(code: str, reason: str) -> ControlDecision:
    return ControlDecision(allowed=False, code=code, reason=reason)


class TaskControlView(BaseModel):
    """The control fields every API/SSE task payload carries (computed in ONE place: Task)."""

    controls: TaskControls
    can_pause: bool
    can_resume: bool
    can_cancel: bool
    cancel_outcome: CancelOutcomeKind | None = None
    control_blocked_reason: str | None = None


class Task(BaseModel):
    """
    Canonical task representation flowing through the system.

    Lifecycle:

        CREATED
          ↓
        INITIALIZED
          ↓
        QUEUED
          ↓
        RUNNING
          ↓
      COMPLETED / FAILED / CANCELLED

    The orchestrator is responsible for initializing execution-specific
    fields such as capability, device and executor selection.
    """

    model_config = ConfigDict(extra="allow")

    id: str = Field(default_factory=lambda: str(uuid4()))
    name: str

    # Human-level information
    user_id: str | None = None
    session_id: str | None = None

    source: TaskSource = TaskSource.USER

    # Normalized task representation
    type: TaskType = Field(default=TaskType.ONE_SHOT)
    action: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)

    # Execution routing
    plugin: str | None = None
    capability: str | None = None
    device_id: str | None = None
    executor_id: str | None = None

    # Lifecycle
    status: TaskStatus = TaskStatus.CREATED
    priority: TaskPriority = TaskPriority.NORMAL

    # Execution controls
    timeout: float = 30.0
    max_retries: int = 0
    retry_count: int = 0

    # Timestamps
    created_at: datetime = Field(default_factory=utc_now)
    initialized_at: datetime | None = None
    queued_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None

    # Result/error
    result: TaskResult | None = None
    error: str | None = None

    requires_confirmation: bool = False  # Whether the task requires user confirmation before execution
    confirmation_reason: str = ""  # The reason for requiring confirmation
    # Set while the task waits for the user: what they are asked to approve and which scopes
    # (once / session / always) the SERVER allows. Cleared when the wait ends.
    confirmation: ConfirmationInfo | None = None

    # Authorization state (typed; tokens are runtime-only and never serialized).
    authorization: TaskAuthorization = Field(default_factory=lambda: TaskAuthorization())

    # Times this task was re-queued because the server stopped under it (not the task's fault,
    # so it does not consume the retry budget).
    recovery_count: int = 0

    # Pause/cancel support, from the capability manifest (or the built-in's definition) — NEVER from
    # LLM/plan output. See pai/common/task_controls.py.
    controls: TaskControls = Field(default_factory=TaskControls)
    # From the capability's manifest (never from the plan or the LLM): deterministic checks on the result, run after the
    # executor reports success (pai.tasks.verification), and what running it again does (pai.tasks.failure uses it:
    # an "irreversible" action whose outcome is unknown is not re-sent automatically).
    postconditions: list[dict[str, Any]] = Field(default_factory=list)
    side_effects: str | None = None

    # Set when the call is handed to the executor/device. Before it, pause/cancel are always real
    # (nothing ran yet); after it, they depend on `controls` and on the device acknowledging.
    dispatched_at: datetime | None = None

    # What a cancel achieved: not_started | acked | abandoned (device may have completed it).
    cancel_outcome: CancelOutcomeKind | None = None

    # Status to return to on resume (RUNNING, QUEUED or RETRYING).
    paused_from: TaskStatus | None = None

    # Error of the last failed attempt (the `error` field is cleared while retrying).
    last_error: str | None = None
    # FailureClass (pai.tasks.failure) of the latest failed attempt; what the retry / recovery decision was based on.
    failure_class: str | None = None

    # While waiting to retry: when the next attempt starts and how long the backoff is.
    next_retry_at: datetime | None = None
    retry_delay_seconds: float | None = None

    # From the capability manifest. False: never auto-retried, never auto-re-sent after an
    # interruption (the action may already have happened); manual retry still works.
    retryable: bool = True

    # The planner's id for this task (what DAG depends_on refers to).
    spec_id: str | None = None

    # Stable across retries/recovery so a device can de-duplicate re-sent work.
    idempotency_key: str | None = None

    # Arbitrary metadata
    metadata: dict[str, Any] = Field(default_factory=dict)

    # Planning relationship
    parent_task_id: str | None = None
    child_task_ids: list[str] = Field(default_factory=list)

    @property
    def terminal(self) -> bool:
        return self.status in {
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }

    @property
    def retry_info(self) -> RetryInfo | None:
        """Set only while the task waits for its next attempt (RETRYING, or paused during that
        wait); None otherwise — so ``retry`` and ``status`` can never disagree."""
        waiting = self.status == TaskStatus.RETRYING
        held = self.status == TaskStatus.PAUSED and self.paused_from == TaskStatus.RETRYING
        if not (waiting or held):
            return None
        return RetryInfo(
            attempt=self.retry_count,
            max_attempts=self.max_retries,
            next_retry_at=None if held else self.next_retry_at,
            delay_seconds=self.retry_delay_seconds or 0.0,
            last_error=self.last_error,
        )

    def schedule_retry(self, delay_seconds: float) -> None:
        """Record when the next attempt starts (call right after moving to RETRYING)."""
        self.retry_delay_seconds = delay_seconds
        self.next_retry_at = utc_now() + timedelta(seconds=delay_seconds)

    def retrying_payload(self) -> dict[str, Any]:
        """Bus payload of ``task.retrying``: the FULL task plus ``retry``."""
        info = self.retry_info
        return {**self.to_dict(), "retry": info.model_dump(mode="json") if info else None}

    @property
    def can_retry(self) -> bool:
        return self.status == TaskStatus.FAILED and self.retry_count < self.max_retries

    # ------------------------------------------------------------------
    # Controls — the ONE place that decides what the user may do (API, UI and admin all use it)
    # ------------------------------------------------------------------

    @property
    def phase(self) -> TaskPhase:
        s = self.status
        if s in (TaskStatus.COMPLETED, TaskStatus.CANCELLED):
            return TaskPhase.FINISHED
        if s == TaskStatus.FAILED:
            return TaskPhase.FINISHED
        if s == TaskStatus.RETRYING or (s == TaskStatus.PAUSED and self.paused_from == TaskStatus.RETRYING):
            return TaskPhase.BACKOFF
        if s in (TaskStatus.CREATED, TaskStatus.INITIALIZED, TaskStatus.QUEUED) or (
            s == TaskStatus.PAUSED and self.paused_from == TaskStatus.QUEUED
        ):
            return TaskPhase.PENDING
        return TaskPhase.DISPATCHED if self.dispatched_at is not None else TaskPhase.STARTING

    def pause_decision(self) -> ControlDecision:
        s, ph = self.status, self.phase
        if ph == TaskPhase.FINISHED:
            return _deny("invalid_state", "The task has already finished.")
        if s == TaskStatus.PAUSED:
            return _deny("invalid_state", "The task is already paused.")
        if s in (TaskStatus.CREATED, TaskStatus.INITIALIZED):
            return _deny("invalid_state", "The task has not started yet.")
        if ph == TaskPhase.DISPATCHED and not self.controls.pause:
            return _deny("control_not_supported", "This action can't be paused once it has started.")
        return _ALLOW

    def resume_decision(self) -> ControlDecision:
        if self.status != TaskStatus.PAUSED:
            return _deny("invalid_state", "The task is not paused.")
        return _ALLOW

    def cancel_decision(self) -> ControlDecision:
        ph = self.phase
        if ph == TaskPhase.FINISHED:
            return _deny("invalid_state", "The task has already finished.")
        if ph == TaskPhase.DISPATCHED and self.controls.cancel == CancelMode.NONE:
            return _deny("control_not_supported", "This action can't be cancelled once it has started.")
        return _ALLOW

    def control_view(self) -> TaskControlView:
        return TaskControlView(
            controls=self.controls,
            can_pause=self.can_pause,
            can_resume=self.can_resume,
            can_cancel=self.can_cancel,
            cancel_outcome=self.cancel_outcome,
            control_blocked_reason=self.control_blocked_reason,
        )

    @property
    def can_pause(self) -> bool:
        return self.pause_decision().allowed

    @property
    def can_resume(self) -> bool:
        return self.resume_decision().allowed

    @property
    def can_cancel(self) -> bool:
        return self.cancel_decision().allowed

    @property
    def control_blocked_reason(self) -> str | None:
        """Why pause/cancel is unavailable, in words a user can read (None if both are)."""
        reasons: list[str] = []
        if self.phase == TaskPhase.FINISHED:
            return None  # nothing to control: not "blocked", just done
        for d in (self.pause_decision(), self.cancel_decision()):
            if not d.allowed and d.reason and d.reason not in reasons:
                reasons.append(d.reason)
        if self.status == TaskStatus.PAUSED:
            reasons = [r for r in reasons if r != "The task is already paused."]
        return " ".join(reasons) or None

    def mark_initialized(
        self,
        *,
        capability: str | None = None,
        device_id: str | None = None,
        executor_id: str | None = None,
    ) -> None:
        self.status = TaskStatus.INITIALIZED
        self.initialized_at = utc_now()

        if capability is not None:
            self.capability = capability

        if device_id is not None:
            self.device_id = device_id

        if executor_id is not None:
            self.executor_id = executor_id

    def mark_queued(self) -> None:
        self.status = TaskStatus.QUEUED
        self.queued_at = utc_now()

    def mark_running(self) -> None:
        self.status = TaskStatus.RUNNING
        self.started_at = utc_now()
        self.next_retry_at = None  # the attempt started: no longer waiting
        self.retry_delay_seconds = None

    def mark_completed(
        self,
        result: TaskResult | None = None,
    ) -> None:
        self.status = TaskStatus.COMPLETED
        self.completed_at = utc_now()
        self.error = None

        if result is not None:
            self.result = result

    def mark_paused(self) -> None:
        self.status = TaskStatus.PAUSED
        self.error = None

    def mark_failed(
        self,
        error: str,
        result: TaskResult | None = None,
    ) -> None:
        self.status = TaskStatus.FAILED
        self.completed_at = utc_now()
        self.error = error
        self.last_error = error
        self.next_retry_at = None
        self.retry_delay_seconds = None

        if result is not None:
            self.result = result

    def mark_cancelled(self, reason: str | None = None) -> None:
        self.status = TaskStatus.CANCELLED
        self.completed_at = utc_now()
        self.error = reason
        self.next_retry_at = None
        self.retry_delay_seconds = None

    def mark_retrying(self) -> None:
        self.retry_count += 1
        self.status = TaskStatus.RETRYING
        self.error = None
        self.result = None
        self.started_at = None
        self.completed_at = None
        self.dispatched_at = None  # the next attempt has not reached the device yet
        self.paused_from = None

    def mark_interrupted(self) -> None:
        """The server stopped while this was in flight: make it runnable again.

        Deliberately outside the normal state machine and not counted as a retry.
        """
        self.status = TaskStatus.INITIALIZED
        self.recovery_count += 1
        self.dispatched_at = None
        self.paused_from = None
        self.error = None
        self.result = None
        self.started_at = None
        self.completed_at = None

    def add_child(self, task_id: str) -> None:
        if task_id not in self.child_task_ids:
            self.child_task_ids.append(task_id)

    def reset(self) -> None:
        """Reset the task to its initial state for retrying."""
        self.status = TaskStatus.CREATED
        self.retry_count = 0
        self.error = None
        self.result = None
        self.started_at = None
        self.completed_at = None

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    async def wait_for_completion(self, timeout: float | None = None) -> TaskResult:
        """
        Wait for the task to reach a terminal state (COMPLETED, FAILED, or CANCELLED).
        If the task is already in a terminal state, return immediately.

        Args:
            timeout: Optional timeout in seconds. If None, wait indefinitely.

        Returns:
            The TaskResult if the task completed successfully.

        Raises:
            asyncio.TimeoutError: If the timeout is reached before the task completes.
            RuntimeError: If the task fails or is cancelled.
        """
        if self.terminal:
            if self.status == TaskStatus.COMPLETED:
                return self.result
            else:
                raise RuntimeError(f"Task {self.id} did not complete successfully: {self.error}")

        # Poll inside the awaited call itself: on timeout / cancellation the poll stops with it
        # (a detached poller task used to keep running forever after a timed-out wait).
        async def _until_terminal() -> None:
            while not self.terminal:
                await asyncio.sleep(0.1)

        await asyncio.wait_for(_until_terminal(), timeout=timeout)
        if self.status == TaskStatus.COMPLETED:
            return self.result
        raise RuntimeError(f"Task {self.id} did not complete successfully: {self.error}")
