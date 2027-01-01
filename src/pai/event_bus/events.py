"""PAI's event names: the :class:`EventType` ``StrEnum`` published on the ``pai_bus`` event bus.

The bus itself (``EventBus``, ``Event``) is the standalone ``pai-bus`` package; it takes any string as an event type, so
these members are passed to ``publish`` / ``subscribe`` as they are.
"""

from enum import StrEnum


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

    # One question for several steps of a script: opened, answered or expired (PAI-ORCH-045, 4.2)
    APPROVAL_GROUP = "approval.group"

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
    SKILL_RUN = "skill.run"  # a skill run started: its steps (the live checklist, PAI-ORCH-023)
    SKILL_STEP = "skill.step"  # one of its steps changed
    SKILL_WAITING = "skill.waiting"  # it stopped at a checkpoint: the question to the user
