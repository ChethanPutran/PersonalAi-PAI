"""Plain data models for the outcome of running a task on an executor (status enum and result record)."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class ExecutionStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ExecutionResult(BaseModel):
    """
    Represents the result of executing a task.
    """

    task_id: str
    """
    The unique identifier of the executed task.
    """

    status: ExecutionStatus
    """
    The status of the execution (e.g., "pending", "running", "completed", "failed").
    """

    message: str | None = None
    """
    An optional message providing additional information about the execution result.
    """

    error: str | None = None
    """
    An optional error message if the execution failed.
    """

    result: dict[str, Any] | None = None
    """
    An optional dictionary containing the result of the execution, if applicable.
    """


class ScheduleStatus(StrEnum):
    SCHEDULED = "scheduled"
    FAILED = "failed"


class ScheduleResult(BaseModel):
    """
    Represents the result of scheduling a task.
    """

    task_id: str
    """
    The unique identifier of the scheduled task.
    """

    status: ScheduleStatus
    """
    The status of the scheduling operation (e.g., "scheduled", "failed").
    """

    message: str | None = None
    """
    An optional message providing additional information about the scheduling result.
    """

    error: str | None = None
    """
    An optional error message if the scheduling operation failed.
    """

    executor_id: str | None = None
    """
    The identifier of the executor to which the task was assigned, if applicable.
    """
