"""Planning domain models."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pai.tasks.models import TaskType

#: Longest JSON Pointer a fan-out may name (the same bound as a reference's path, planning/references.py).
_MAX_FOREACH_POINTER_LEN = 200
#: Longest step title a client is sent (the chat's plan card, ``TaskSpec.title``).
STEP_TITLE_MAX_CHARS = 80


def utc_now() -> datetime:
    return datetime.now(UTC)


class PlanStatus(StrEnum):
    CREATED = "created"
    VERIFIED = "verified"
    EXECUTING = "executing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"  # the process stopped while it was running (see pai.plans)
    SUPERSEDED = "superseded"  # replaced by a newer plan of the same goal


class PlanTaskStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    BLOCKED = "blocked"


class ForeachSpec(BaseModel):
    """A task's `foreach`: run it once per item of the list at `path` in task `task`'s output (design PAI-ORCH-006).

    Written by the planner, so every field is checked; the caps the planner may give only LOWER the security settings
    (`security.authorization.foreach_*`), never raise them (planning/foreach.py)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task: str = Field(min_length=1, max_length=120)
    path: str = ""
    max_items: int | None = Field(default=None, ge=1)
    max_concurrency: int | None = Field(default=None, ge=1)

    @field_validator("path")
    @classmethod
    def _plain_pointer(cls, value: str) -> str:
        if value and not value.startswith("/"):
            raise ValueError(f'path {value!r} must be a JSON Pointer starting with "/"')
        if len(value) > _MAX_FOREACH_POINTER_LEN or "*" in value.split("/")[1:]:
            raise ValueError(f"path {value!r} is too long or holds '*': name ONE list")
        return value


class ScriptCallForm(StrEnum):
    """How often a call of a script is made."""

    ONCE = "once"
    MAYBE = "maybe"  # only if the results of earlier steps lead there
    EACH = "each"  # once per round of a loop


class ScriptCall(BaseModel):
    """Ties a task to its call in the script it was compiled from (design PAI-ORCH-044, section 5.2).

    Written by the compiler from the text of the script, never by the model."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line: int = Field(ge=1)
    form: ScriptCallForm = ScriptCallForm.ONCE
    computed: dict[str, str] = Field(
        default_factory=dict, description="Parameter worked out from results -> its text in the script"
    )
    reads: tuple[str, ...] = Field(default=(), description="Steps whose results can reach a parameter")
    decided_by: tuple[str, ...] = Field(default=(), description="Steps whose results can decide whether it runs")
    in_try: bool = Field(default=False, description="The script says what to do when it fails")
    beside: dict[str, int] = Field(
        default_factory=dict,
        description="Earlier steps in the same loops whose order with this one matters -> how many loops they share",
    )

    @property
    def is_open(self) -> bool:
        """Whether the script still has to say something: a value, whether the step is needed, or how often."""
        return self.form is not ScriptCallForm.ONCE or bool(self.computed or self.decided_by)


@dataclass
class TaskSpec:
    """
    Task description produced by the planner.

    This is deliberately NOT the runtime Task model from pai.tasks.
    The planning layer only describes what needs to be done.
    """

    name: str = ""  # defaults to the capability / id (see __post_init__)
    input: str = ""
    type: TaskType = TaskType.ONE_SHOT
    parameters: dict[str, Any] = field(default_factory=dict)

    id: str = field(default_factory=lambda: f"task_{uuid.uuid4().hex[:12]}")

    # Executor/capability requirements.
    capability: str | None = None
    preferred_executor: str | None = None
    preferred_device: str | None = None

    # Task dependencies.
    depends_on: list[str] = field(default_factory=list)

    # Planning metadata.
    timeout: float = field(default=10)  # 10s
    retry_count: int = 3
    metadata: dict[str, Any] = field(default_factory=dict)

    status: PlanTaskStatus = PlanTaskStatus.PENDING

    # Populated from the capability schema at decompose time
    requires_confirmation: bool = False
    confirmation_reason: str = ""
    # Populated from the capability manifest (never from LLM output); the TaskManager
    # re-resolves it authoritatively. False => no automatic retry / re-send.
    retryable: bool = True
    # Fan-out (planning/foreach.py): run once per item of an earlier task's list. None = an ordinary task.
    foreach: ForeachSpec | None = None
    # A call of a script (planning/script/compile.py). None = a task of a JSON plan.
    script: ScriptCall | None = None
    # Steps that have to have ENDED before this one starts, whatever their outcome (`depends_on`: have succeeded).
    after: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # The planner often omits these; sensible defaults beat a TypeError mid-plan.
        if not self.name:
            self.name = self.capability or self.id
        if self.timeout is None:
            self.timeout = 10

    @property
    def title(self) -> str:
        """The step's human title for a client: the planner's ``name`` (the same text the Tasks list shows as the task's
        title), on one line and at most ``STEP_TITLE_MAX_CHARS``. The decomposer's ``<capability>_task`` placeholder
        for an unnamed step, or no name at all, gives the capability id."""
        name = " ".join(self.name.split())
        if not name or name == f"{self.capability}_task":
            name = self.capability or self.id
        if len(name) <= STEP_TITLE_MAX_CHARS:
            return name
        return name[: STEP_TITLE_MAX_CHARS - 1].rstrip() + "…"

    def to_dict(self) -> dict[str, Any]:
        out = self._base_dict()
        if self.foreach is not None:  # only when set: plans without fan-out keep their stored shape
            out["foreach"] = self.foreach.model_dump(exclude_none=True)
        if self.script is not None:  # the same for the two fields of a script
            out["script"] = self.script.model_dump(mode="json")
        if self.after:
            out["after"] = list(self.after)
        return out

    def _base_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "name": self.name,
            "parameters": self.parameters,
            "capability": self.capability,
            "preferred_executor": self.preferred_executor,
            "preferred_device": self.preferred_device,
            "depends_on": self.depends_on,
            "timeout": self.timeout,
            "retry_count": self.retry_count,
            "metadata": self.metadata,
            "status": self.status.value,
            "requires_confirmation": self.requires_confirmation,
            "confirmation_reason": self.confirmation_reason,
            "retryable": self.retryable,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskSpec:
        status = data.get("status", PlanTaskStatus.PENDING)

        if not isinstance(status, PlanTaskStatus):
            status = PlanTaskStatus(status)

        name = data.get("name", f"task_{uuid.uuid4().hex[:12]}")

        return cls(
            id=data.get("id", f"task_{uuid.uuid4().hex[:12]}"),
            input=data.get("input", ""),
            type=TaskType(data.get("type", TaskType.ONE_SHOT)),
            name=name,
            parameters=data.get(
                "parameters",
                data.get("params", {}),
            ),
            capability=data.get("capability"),
            preferred_executor=data.get("preferred_executor"),
            preferred_device=data.get("preferred_device"),
            depends_on=list(data.get("depends_on", [])),
            timeout=data.get("timeout", 10),
            retry_count=int(data.get("retry_count", cls.retry_count)),
            metadata=dict(data.get("metadata", {})),
            status=status,
            requires_confirmation=bool(data.get("requires_confirmation", False)),
            confirmation_reason=str(data.get("confirmation_reason", "")),
            retryable=bool(data.get("retryable", True)),
            foreach=ForeachSpec.model_validate(data["foreach"]) if data.get("foreach") else None,
            script=ScriptCall.model_validate(data["script"]) if data.get("script") else None,
            after=list(data.get("after") or []),
        )


@dataclass
class Plan:
    """
    Planner output.

    A Plan contains TaskSpec objects but does not execute them.
    """

    goal: str
    tasks: list[TaskSpec]

    id: str = field(default_factory=lambda: f"plan_{uuid.uuid4().hex[:12]}")
    status: PlanStatus = PlanStatus.CREATED

    context: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)

    verification_issues: list[str] = field(default_factory=list)

    def task_map(self) -> dict[str, TaskSpec]:
        return {task.id: task for task in self.tasks}

    def dependencies(self) -> dict[str, list[str]]:
        return {task.id: list(task.depends_on) for task in self.tasks if task.depends_on}

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "goal": self.goal,
            "tasks": [task.to_dict() for task in self.tasks],
            "status": self.status.value,
            "context": self.context,
            "metadata": self.metadata,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "verification_issues": self.verification_issues,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Plan:
        status = data.get("status", PlanStatus.CREATED)

        if not isinstance(status, PlanStatus):
            status = PlanStatus(status)

        return cls(
            id=data["id"],
            goal=data["goal"],
            tasks=[TaskSpec.from_dict(task) for task in data.get("tasks", [])],
            status=status,
            context=dict(data.get("context", {})),
            metadata=dict(data.get("metadata", {})),
            created_at=datetime.fromisoformat(data["created_at"]) if data.get("created_at") else utc_now(),
            updated_at=datetime.fromisoformat(data["updated_at"]) if data.get("updated_at") else utc_now(),
            verification_issues=list(data.get("verification_issues", [])),
        )
