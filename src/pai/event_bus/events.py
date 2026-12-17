"""Event types and the :class:`Event` / :class:`EventResponse` dataclasses carried by the event bus."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class EventType(StrEnum):
    """Built-in PAI event types."""

    # Tasks
    TASK_CREATED = "task.created"
    TASK_UPDATED = "task.updated"
    TASK_STARTED = "task.started"
    TASK_DISPATCHED = "task.dispatched"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    TASK_CANCELLED = "task.cancelled"
    TASK_CONFIRMATION_REQUESTED = "task.confirmation_requested"
    TASK_CONFIRMATION_RESOLVED = "task.confirmation_resolved"  # answered (approved / denied) on ANY device
    TASK_STREAM = "task.stream"
    TASK_CONTROL_ACK = "task.control_ack"
    TASK_RETRYING = "task.retrying"

    # Memory
    MEMORY_UPDATED = "memory.updated"
    MEMORY_CREATED = "memory.created"
    MEMORY_DELETED = "memory.deleted"
    MEMORY_STORED = "memory.stored"
    MEMORY_CONSOLIDATED = "memory.consolidated"
    MEMORY_MANAGER_INITIALIZED = "memory.memory_manager_initialized"

    # Plugins
    PLUGIN_LOADED = "plugin.loaded"
    PLUGIN_STARTED = "plugin.started"
    PLUGIN_STOPPED = "plugin.stopped"
    PLUGIN_FAILED = "plugin.failed"

    # Agents
    AGENT_GOAL = "agent.goal"
    AGENT_STARTED = "agent.started"
    AGENT_COMPLETED = "agent.completed"
    AGENT_FAILED = "agent.failed"

    # Devices
    DEVICE_CONNECTED = "device.connected"
    DEVICE_DISCONNECTED = "device.disconnected"
    DEVICE_STATUS = "device.status"
    DEVICE_REGISTERED = "device.registered"
    DEVICE_UNREGISTERED = "device.unregistered"
    DEVICE_METADATA_REFRESHED = "device.metadata_refreshed"
    DEVICE_OWNERSHIP_ASSIGNED = "device.ownership_assigned"
    DEVICE_REMOTE_ACCESS_CHANGED = "device.remote_access_changed"
    DEVICE_LOG_STREAMING_CHANGED = "device.log_streaming_changed"
    DEVICE_TERMINAL_CHANGED = "device.terminal_changed"
    # Newest resource figures of a device (admin live view; throttled per device, never recorded in admin history)
    DEVICE_RESOURCES = "device.resources"

    # Execution
    EXECUTION_STARTED = "execution.started"
    EXECUTION_COMPLETED = "execution.completed"
    EXECUTION_FAILED = "execution.failed"

    # Executor
    EXECUTOR_REGISTERED = "executor.registered"
    EXECUTOR_UNREGISTERED = "executor.unregistered"
    EXECUTOR_STATUS = "executor.status"
    EXECUTOR_ERROR = "executor.error"
    EXECUTOR_FAILED = "executor.failed"
    EXECUTOR_STARTED = "executor.started"
    EXECUTOR_STOPPED = "executor.stopped"

    # Plan
    PLAN_CREATING = "plan.creating"
    PLAN_CREATED = "plan.created"
    PLAN_FAILED = "plan.failed"

    # DAG
    DAG_STARTED = "dag.started"
    DAG_COMPLETED = "dag.completed"
    DAG_FAILED = "dag.failed"
    DAG_ROUND_COMPLETED = "dag.round_completed"  # legacy; scheduler is no longer round-based
    DAG_TASK_STARTED = "dag.task_started"
    DAG_TASK_FINISHED = "dag.task_finished"

    # Registry
    PLUGIN_MANAGER_INITIALIZED = "plugin.plugin_manager_initialized"
    PLUGIN_CONFIG_UPDATED = "plugin.config_updated"
    PLUGIN_ERROR_RECORDED = "plugin.error_recorded"
    PLUGIN_OPERATION = "plugin.operation"
    PLUGIN_RECONCILED = "plugin.reconciled"

    # Managed cloud servers
    MANAGED_SERVER_UPDATED = "managed_server.updated"

    # Admin alerts (pai.alerts): fired, acknowledged or resolved
    ALERT_CHANGED = "alert.changed"

    # Chat
    CHAT_DELTA = "chat.delta"
    CHAT_REPLY_DONE = "chat.reply_done"
    CHAT_STATUS = "chat.status"


@dataclass(slots=True)
class Event:
    """
    Canonical event exchanged inside PAI.

    `event_id`
        Unique identifier for this event.

    `event_type`
        Event subject/type.

    `data`
        Event payload.

    `source`
        Component that generated the event.

    `correlation_id`
        Used to associate related events, especially request/response flows.

    `timestamp`
        UTC creation time.
    """

    event_type: str
    data: dict[str, Any] = field(default_factory=dict)

    source: str | None = None
    correlation_id: str | None = None
    event_id: str = field(default_factory=lambda: str(uuid4()))
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    # (trace id, span id) of the code that published it, so a slow or failing handler can be traced under that request.
    # Local only: never serialized.
    trace: tuple[str, str] | None = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the event into a JSON-compatible dictionary."""
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "data": self.data,
            "source": self.source,
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp.isoformat(),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Event:
        """Create an Event from a serialized dictionary."""

        timestamp = payload.get("timestamp")

        if isinstance(timestamp, str):
            timestamp = datetime.fromisoformat(timestamp)

        if timestamp is None:
            timestamp = datetime.now(UTC)

        return cls(
            event_id=payload.get("event_id", str(uuid4())),
            event_type=str(payload.get("event_type") or payload.get("type")),
            data=dict(payload.get("data") or {}),
            source=payload.get("source"),
            correlation_id=payload.get("correlation_id"),
            timestamp=timestamp,
        )

    def to_json_dict(self) -> dict[str, Any]:
        """
        Alias intended for transport serialization.

        Kept separate from `to_dict()` so transport-specific serialization
        can evolve later without changing callers.
        """
        return self.to_dict()


@dataclass(slots=True)
class EventResponse:
    """
    Response associated with an event/request correlation ID.
    """

    correlation_id: str
    data: dict[str, Any] = field(default_factory=dict)
    source: str | None = None
    success: bool = True
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "data": self.data,
            "source": self.source,
            "success": self.success,
            "error": self.error,
        }
