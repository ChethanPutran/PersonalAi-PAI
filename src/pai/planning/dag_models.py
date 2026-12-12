"""Typed results and event payloads for DAG execution (no raw dicts)."""
from __future__ import annotations

from enum import StrEnum
from typing import List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from pai.tasks.models import TaskResult


class DagStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"


class SkippedTask(BaseModel):
    """A task that never ran because a dependency failed (or was unknown)."""
    task_id: str                       # spec id
    status: Literal["skipped"] = "skipped"
    error: str
    capability: Optional[str] = None   # what the skipped step was going to do (for the reply and traces)


class DagResult(BaseModel):
    """Outcome of DAGScheduler.execute. ids are *spec* ids (what depends_on uses)."""
    status: DagStatus
    results: List[Union[TaskResult, SkippedTask]] = Field(default_factory=list)
    completed: List[str] = Field(default_factory=list)
    failed: List[str] = Field(default_factory=list)
    skipped: List[str] = Field(default_factory=list)
    reused: List[str] = Field(default_factory=list)   # spec ids taken from `prior_outputs` instead of being run (also in `completed`)


class CancelOutcome(StrEnum):
    CANCELLED_RUNNING = "cancelled_running"      # was executing; the task was killed
    CANCELLED_PENDING = "cancelled_pending"      # hadn't started; it (and its dependents) won't run
    ALREADY_FINISHED = "already_finished"
    NOT_FOUND = "not_found"
    NOT_CANCELLABLE = "not_cancellable"          # the capability can't be cancelled once started


# ---- event payloads ------------------------------------------------------

class DagEvent(BaseModel):
    """Common routing fields; `session_id` lets the status stream filter per user session."""
    model_config = ConfigDict(frozen=True)
    request_id: str
    user_id: str
    session_id: Optional[str] = None


class DagStartedEvent(DagEvent):
    task_count: int
    max_concurrency: int
    task_ids: List[str]


class DagTaskStartedEvent(DagEvent):
    task_id: str
    capability: Optional[str] = None


class DagTaskFinishedEvent(DagEvent):
    task_id: str
    capability: Optional[str] = None
    status: Literal["completed", "failed", "skipped", "submitted"]
    error: Optional[str] = None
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
from typing import Optional as _Opt  # noqa: E402


class NodeStatus(StrEnum):
    PENDING = "pending"        # waiting for its dependencies
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"        # a dependency failed / was cancelled
    CANCELLED = "cancelled"    # killed by a user / admin


class DagRunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"    # the whole run was killed


class DagNodeSnapshot(BaseModel):
    spec_id: str
    capability: _Opt[str] = None
    task_type: str = "one_shot"
    status: NodeStatus = NodeStatus.PENDING
    runtime_task_id: _Opt[str] = None      # the TaskManager task backing this node (once it exists)
    recovered: bool = False                # live view only: the task was re-queued after a server restart
    paused: bool = False                   # live view only: the backing task is paused by a user (status stays `running`)
    depends_on: List[str] = Field(default_factory=list)
    started_at: _Opt[datetime] = None
    finished_at: _Opt[datetime] = None
    duration_ms: _Opt[float] = None
    error: _Opt[str] = None


class DagEdge(BaseModel):
    source: str                # dependency
    target: str                # dependent


class DagCounts(BaseModel):
    pending: int = 0
    running: int = 0
    completed: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0


class DagSnapshot(BaseModel):
    """Point-in-time picture of one DAG run (live or finished)."""
    request_id: str
    user_id: str
    session_id: _Opt[str] = None
    status: DagRunStatus = DagRunStatus.RUNNING
    started_at: datetime
    finished_at: _Opt[datetime] = None
    duration_ms: _Opt[float] = None
    nodes: List[DagNodeSnapshot] = Field(default_factory=list)
    edges: List[DagEdge] = Field(default_factory=list)
    counts: DagCounts = Field(default_factory=DagCounts)
    interrupted: bool = False              # the server stopped while this run was live (its tasks may be re-queued on start)
    recovered: bool = False                # some of its tasks are being re-run after a restart; the graph itself cannot continue


class KillRunResult(BaseModel):
    request_id: str
    cancelled_running: int = 0
    cancelled_pending: int = 0
    already_finished: int = 0
    not_cancellable: int = 0
