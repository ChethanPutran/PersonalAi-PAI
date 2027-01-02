"""Typed results and event payloads for DAG execution (no raw dicts)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from pai.planning.script.prepared import StepOutcome
from pai.tasks.models import TaskResult


def _is_empty(value: object) -> bool:
    """A field only script plans use is left out of everything else, which keeps its shape."""
    return not value


class DagStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"


class SkippedTask(BaseModel):
    """A task that never ran because a dependency failed (or was unknown)."""

    task_id: str  # spec id
    status: Literal["skipped"] = "skipped"
    error: str
    capability: str | None = None  # what the skipped step was going to do (for the reply and traces)


class DagResult(BaseModel):
    """Outcome of DAGScheduler.execute. ids are *spec* ids (what depends_on uses)."""

    status: DagStatus
    results: list[TaskResult | SkippedTask] = Field(default_factory=list)
    completed: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    reused: list[str] = Field(
        default_factory=list
    )  # spec ids taken from `prior_outputs` instead of being run (also in `completed`)
    not_needed: list[str] = Field(default_factory=list, exclude_if=_is_empty)  # a script did not come to these steps
    handled: list[str] = Field(  # failed or skipped, and the script said what to do then (`try`)
        default_factory=list, exclude_if=_is_empty
    )
    outcomes: dict[str, StepOutcome] = Field(  # how each step of a script ended, for what the script prints
        default_factory=dict, exclude=True
    )


class CancelOutcome(StrEnum):
    CANCELLED_RUNNING = "cancelled_running"  # was executing; the task was killed
    CANCELLED_PENDING = "cancelled_pending"  # hadn't started; it (and its dependents) won't run
    ALREADY_FINISHED = "already_finished"
    NOT_FOUND = "not_found"
    NOT_CANCELLABLE = "not_cancellable"  # the capability can't be cancelled once started


# ---- event payloads ------------------------------------------------------


class DagEvent(BaseModel):
    """Common routing fields; `session_id` lets the status stream filter per user session."""

    model_config = ConfigDict(frozen=True)
    request_id: str
    user_id: str
    session_id: str | None = None


class DagPlanStep(BaseModel):
    """One step of the plan a DAG run is about to execute, as a client shows it (the chat's plan card)."""

    model_config = ConfigDict(frozen=True)
    task_id: str
    capability: str | None = None
    title: str  # TaskSpec.title: the planner's step name, one line, bounded
    device_id: str | None = None  # the device the plan names; the router may still pick another at run time
    depends_on: list[str] = Field(default_factory=list)


class DagStartedEvent(DagEvent):
    task_count: int
    max_concurrency: int
    task_ids: list[str]
    # What will run, before anything runs (optional: older consumers read only the fields above).
    steps: list[DagPlanStep] = Field(default_factory=list)
    stage: int | None = None  # ExecutionContext.stage: a later stage or a replacement plan has its own number
    # A script that was written again: its steps are also those of the script before, whose results it uses.
    goes_on: bool = False


class DagTaskStartedEvent(DagEvent):
    task_id: str
    capability: str | None = None
    title: str | None = None
    device_id: str | None = None  # the planned device (the one it really runs on is on the finished event)


class DagTaskFinishedEvent(DagEvent):
    task_id: str
    capability: str | None = None
    status: Literal["completed", "failed", "skipped", "submitted", "not_needed"]
    error: str | None = None
    title: str | None = None
    device_id: str | None = None  # the device that ran it (TaskResult.device_id), when known
    duration_ms: int | None = None  # wall time from its start event to its end; None when it never started here
    reused: bool = False  # nothing ran: the same call of the script before had its result already
    summary: str | None = None  # what it produced, built in code from the output's shape (planning.step_summary)
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    total: int = 0


class DagFinishedEvent(DagEvent):
    status: DagStatus
    completed: int
    failed: int
    skipped: int
    duration_ms: float


class DagFailedEvent(DagEvent):
    """Emitted when the DAG is rejected before running (e.g. a cycle)."""

    error: str


# ---- live view of a run (admin DAG view) ---------------------------------

from datetime import datetime  # noqa: E402


class NodeStatus(StrEnum):
    PENDING = "pending"  # waiting for its dependencies
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"  # a dependency failed / was cancelled
    CANCELLED = "cancelled"  # killed by a user / admin
    NOT_NEEDED = "not_needed"  # the script of the plan did not come to this step; counts as done


class DagRunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"  # the whole run was killed


class DagNodeSnapshot(BaseModel):
    spec_id: str
    capability: str | None = None
    task_type: str = "one_shot"
    status: NodeStatus = NodeStatus.PENDING
    runtime_task_id: str | None = None  # the TaskManager task backing this node (once it exists)
    recovered: bool = False  # live view only: the task was re-queued after a server restart
    paused: bool = False  # live view only: the backing task is paused by a user (status stays `running`)
    depends_on: list[str] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: float | None = None
    error: str | None = None


class DagEdge(BaseModel):
    source: str  # dependency
    target: str  # dependent


class DagCounts(BaseModel):
    pending: int = 0
    running: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0
    not_needed: int = Field(default=0, exclude_if=_is_empty)


class DagSnapshot(BaseModel):
    """Point-in-time picture of one DAG run (live or finished)."""

    request_id: str
    user_id: str
    session_id: str | None = None
    status: DagRunStatus = DagRunStatus.RUNNING
    started_at: datetime
    finished_at: datetime | None = None
    duration_ms: float | None = None
    nodes: list[DagNodeSnapshot] = Field(default_factory=list)
    edges: list[DagEdge] = Field(default_factory=list)
    counts: DagCounts = Field(default_factory=DagCounts)
    interrupted: bool = False  # the server stopped while this run was live (its tasks may be re-queued on start)
    recovered: bool = False  # some of its tasks are being re-run after a restart; the graph itself cannot continue


class KillRunResult(BaseModel):
    request_id: str
    cancelled_running: int = 0
    cancelled_pending: int = 0
    already_finished: int = 0
    not_cancellable: int = 0
