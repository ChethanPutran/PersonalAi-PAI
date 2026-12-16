"""Typed request/response models of the admin API (no raw dicts in handlers)."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator

from pai.common.enums.llm import LLMRouteName
from pai.planning.dag_models import CancelOutcome, DagSnapshot
from pai.tasks.models import Task, TaskStatus, TaskType

_SPEC_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


# ------------------------------------------------------------------ tasks


class AdminTask(BaseModel):
    """One task, as the admin sees it (all users)."""

    id: str
    name: str
    status: TaskStatus
    type: str
    capability: str | None = None
    plugin: str | None = None
    user_id: str | None = None
    session_id: str | None = None
    device_id: str | None = None
    executor_id: str | None = None
    request_id: str | None = None  # the DAG run it belongs to
    spec_id: str | None = None  # its node id inside that run
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: float | None = None
    retry_count: int = 0
    max_retries: int = 0
    error: str | None = None
    requires_confirmation: bool = False

    @classmethod
    def from_task(cls, t: Task) -> AdminTask:
        end = t.completed_at
        dur = None
        if t.started_at is not None:
            dur = round(((end or datetime.now(t.started_at.tzinfo)) - t.started_at).total_seconds() * 1000, 1)
        # idempotency_key is "<request_id>:<spec_id>"; strip the known spec_id suffix
        key, request_id = t.idempotency_key, None
        if key and t.spec_id and key.endswith(f":{t.spec_id}"):
            request_id = key[: -(len(t.spec_id) + 1)] or None
        return cls(
            id=t.id,
            name=t.name,
            status=t.status,
            type=t.type.value,
            capability=t.capability,
            plugin=t.plugin,
            user_id=t.user_id,
            session_id=t.session_id,
            device_id=t.device_id,
            executor_id=t.executor_id,
            request_id=request_id,
            spec_id=t.spec_id,
            created_at=t.created_at,
            started_at=t.started_at,
            completed_at=end,
            duration_ms=dur,
            retry_count=t.retry_count,
            max_retries=t.max_retries,
            error=t.error,
            requires_confirmation=t.requires_confirmation,
        )


class TaskPage(BaseModel):
    items: list[AdminTask]
    total: int
    offset: int
    limit: int


class TaskActionResponse(BaseModel):
    task: AdminTask


# --------------------------------------------------------------- overview


class TaskCounts(BaseModel):
    created: int = 0
    pending: int = 0
    initialized: int = 0
    queued: int = 0
    running: int = 0
    paused: int = 0
    retrying: int = 0
    completed: int = 0
    failed: int = 0
    cancelled: int = 0

    @property
    def active(self) -> int:
        return self.created + self.pending + self.initialized + self.queued + self.running + self.paused + self.retrying


class ExecutorInfo(BaseModel):
    name: str
    running: bool
    kind: str


class DeviceCounts(BaseModel):
    total: int = 0
    connected: int = 0


class VoiceInfo(BaseModel):
    available: bool
    stt: str | None = None
    tts: str | None = None
    active_sessions: int = 0
    reason: str = ""


class ProcessResources(BaseModel):
    """Always-available process vitals (works without the observability resources module)."""

    rss_mb: float
    threads: int
    asyncio_tasks: int
    open_fds: int | None = None
    uptime_seconds: float
    gc_objects: int


class OverviewResponse(BaseModel):
    tasks: TaskCounts
    active_tasks: int
    active_dags: int
    dags_in_history: int
    devices: DeviceCounts
    executors: list[ExecutorInfo]
    voice: VoiceInfo
    process: ProcessResources
    # Extra resource figures when pai.observability.resources is available (pass-through).
    resources: dict[str, Any] | None = None
    test_capabilities_enabled: bool = False
    dev_tools_enabled: bool = False  # Plugin Lab available (admin.dev_tools AND a development environment)
    server_time: datetime


# ------------------------------------------------------------------- DAGs


class DagListResponse(BaseModel):
    runs: list[DagSnapshot]
    retention_days: int | None = None  # how far back finished runs are kept (None = in memory only)


class KillTaskResponse(BaseModel):
    task_id: str
    status: TaskStatus


# -------------------------------------------------------------------- run


class NodeSpec(BaseModel):
    id: str
    capability: str = Field(min_length=1, max_length=120)
    parameters: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, max_length=50)
    type: TaskType = TaskType.ONE_SHOT
    timeout: float | None = Field(default=None, gt=0, le=3600)
    name: str | None = Field(default=None, max_length=120)

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not _SPEC_ID.match(v):
            raise ValueError("id must be 1-64 chars of letters, digits, _ . : -")
        return v


class RunDagRequest(BaseModel):
    tasks: list[NodeSpec] = Field(min_length=1, max_length=50)
    label: str = Field(default="admin dag", max_length=120)


class RunGoalRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=2000)
    session_id: str | None = None


class DemoKind(StrEnum):
    FANOUT = "fanout"
    CHAIN = "chain"
    LONG_RUNNING = "long_running"
    FAILURE_SKIP = "failure_skip"


class RunAccepted(BaseModel):
    request_id: str
    kind: str  # "goal" | "dag" | "demo:<kind>"
    status: str = "started"
    task_count: int | None = None


class DemoInfo(BaseModel):
    kind: DemoKind
    title: str
    description: str


class CapabilityInfo(BaseModel):
    id: str
    description: str = ""
    test: bool = False
    parameters: dict[str, Any] | None = None  # JSON Schema (inherently free-form)


class CapabilityList(BaseModel):
    capabilities: list[CapabilityInfo]
    test_capabilities_enabled: bool
    demos: list[DemoInfo]


# ---------------------------------------------------------------- test tools


class TtsRequest(BaseModel):
    text: str = Field(min_length=1)
    voice: str | None = None


class SttResponse(BaseModel):
    text: str
    audio_seconds: float
    elapsed_ms: float
    provider: str


class VoiceStatus(BaseModel):
    available: bool
    reason: str = ""
    stt: str | None = None
    tts: str | None = None
    partial_transcripts: bool = False
    input_sample_rate: int
    output_sample_rate: int


class LlmTestRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)


class LlmRunRequest(BaseModel):
    """One non-streaming call through the LLM router, for the admin "LLM test" window."""

    role: LLMRouteName = Field(default=LLMRouteName.DEFAULT)  # which llm_routes entry to use
    model: str | None = Field(default=None, max_length=200)  # overrides the route's model
    system: str | None = Field(default=None, max_length=8000)
    prompt: str = Field(min_length=1, max_length=8000)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=512, ge=1, le=8192)
    thinking: bool | None = None  # local-kind provider only; None = that provider's `thinking` setting


class NodeKillResponse(BaseModel):
    request_id: str
    spec_id: str
    outcome: CancelOutcome


class ErrorDetail(BaseModel):
    message: str
    issues: list[str] = Field(default_factory=list)
    code: str | None = None  # e.g. control_not_supported | control_not_acknowledged | invalid_state
