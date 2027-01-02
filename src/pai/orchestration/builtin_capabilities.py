"""Registry for capabilities implemented natively by the backend."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from pai.common.enums.task import TaskType
from pai.common.task_controls import CancelMode, TaskControls


@dataclass(frozen=True)
class BuiltinCapability:
    id: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Awaitable[Any]]
    # What the user may do while it runs. Built-ins run in-process and are cooperative about
    # cancellation (the await they sit in is interrupted); none can pause unless it opts in AND
    # its handler checks the pause gate (see PauseGate).
    controls: TaskControls = field(default_factory=lambda: TaskControls(pause=False, cancel=CancelMode.COOPERATIVE))
    # How it runs (same meaning as the manifest `taskType`). Declared by the capability, never by the LLM.
    task_type: TaskType = TaskType.ONE_SHOT
    timeout_seconds: float | None = None
    # Belongs to a built-in PLUGIN (e.g. "agent") the user has to enable before the capability is offered to
    # them. Plain built-ins (chat, tasks, schedules) stay always available.
    plugin_id: str = "builtin"
    requires_user_enable: bool = False
    # Ask the user before it runs (the same approval dialog as a plugin capability: once / this session, parameters
    # shown, risk from the static registry). Built-ins otherwise skip authorization, so this is how one opts in.
    requires_confirmation: bool = False
    confirmation_reason: str = ""
    # Shape of the result (JSON-Schema subset, like a manifest `outputSchema`): lets a plan pass a field of it to a later task.
    output: dict[str, Any] | None = None


class BuiltinCapabilityRegistry:
    """Holds every system-provided capability. Parallel to PluginManager's
    catalog but never depends on a user installing/enabling anything."""

    def __init__(self) -> None:
        self._caps: dict[str, BuiltinCapability] = {}
        self._hidden: set[str] = set()  # switched off: still registered, but nothing lists them

    def register(self, cap: BuiltinCapability) -> None:
        self._caps[cap.id] = cap

    def get(self, cap_id: str) -> BuiltinCapability | None:
        return self._caps.get(cap_id)

    def has(self, cap_id: str) -> bool:
        return cap_id in self._caps

    def list_all(self) -> list[BuiltinCapability]:
        return list(self._caps.values())

    def set_offered(self, cap_id: str, offered: bool) -> None:
        """List a capability or not, for a setting that changes at run time. Its handler checks the setting too."""
        if offered:
            self._hidden.discard(cap_id)
        else:
            self._hidden.add(cap_id)

    def describe_with_schema(self) -> dict[str, dict[str, Any]]:
        """Same shape as CapabilityRouter.describe_capabilities_with_schema()."""
        return {
            c.id: {
                "id": c.id,
                "description": c.description,
                "parameters": c.parameters,
                "output": c.output,
                "task_type": c.task_type.value,
                "timeout_seconds": c.timeout_seconds,
                "requires_user_enable": c.requires_user_enable,
                "targets": [
                    {
                        "plugin_id": c.plugin_id,
                        "device_id": "self",  # sentinel — no real device
                        "executor_id": "builtin_executor",
                        "device_type": "server",
                    },
                ],
            }
            for c in self._caps.values()
            if c.id not in self._hidden
        }
