"""Built-in capabilities for task queries."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pai.common.extent import COUNTED, counted
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.orchestration.builtin_plugins import BuiltinPlugin
from pai.tasks.models import TaskStatus

if TYPE_CHECKING:
    from pai.tasks.manager import TaskManager

_S = {"type": "string"}
_DEFAULT_SHOWN = 50
_MAX_SHOWN = 200
_ALL = {"", "all", "any", "*", "none"}
_TASK_ROW = {"type": "object", "properties": {"id": _S, "title": _S, "status": _S, "capability": _S, "created_at": _S}}


def build_task_capabilities(task_manager: TaskManager) -> list[BuiltinCapability]:
    async def _list(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        raw = str(params.get("status") or "").strip().lower()
        if raw in _ALL:
            status = None  # "all" is what a model writes for "no filter"
        else:
            try:
                status = TaskStatus(raw)
            except ValueError:
                valid = ", ".join(s.value for s in TaskStatus)
                raise ValueError(f"unknown task status {raw!r}; use one of: {valid}, or leave it out for all") from None
        tasks = await task_manager.list(
            user_id=user_id,
            status=status,
        )
        limit = max(1, min(int(params.get("limit") or _DEFAULT_SHOWN), _MAX_SHOWN))
        return {
            **counted(min(limit, len(tasks)), len(tasks)),
            "tasks": [
                {
                    "id": t.id,
                    "title": t.name,
                    "status": t.status.value,
                    "capability": t.capability,
                    "created_at": t.created_at.isoformat(),
                }
                for t in tasks[:limit]
            ]
        }

    async def _get(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        t = await task_manager.get(params["task_id"])
        if t.user_id != user_id:
            raise ValueError(f"Task {params['task_id']} not found")
        return t.to_dict()

    return [
        BuiltinCapability(
            id="task.list",
            description=(
                "List the user's tasks, past and current, newest first: id, title, status, capability and creation "
                "time (ISO 8601). Filter by status or list every task."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": [s.value for s in TaskStatus],
                        "description": "Only tasks in this state. Leave it out to list every task.",
                    },
                    "limit": {
                        "type": "integer",
                        "default": _DEFAULT_SHOWN,
                        "minimum": 1,
                        "maximum": _MAX_SHOWN,
                        "description": f"Most tasks to return, newest first (1 to {_MAX_SHOWN}, default {_DEFAULT_SHOWN}).",
                    },
                },
            },
            output={"type": "object", "properties": {**COUNTED, "tasks": {"type": "array", "items": _TASK_ROW}}},
            handler=_list,
        ),
        BuiltinCapability(
            id="task.get",
            description=(
                "Get every stored detail of one of the user's own tasks by its id: name, status, capability, "
                "parameters, result and error. Someone else's or an unknown id is reported as not found."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "The task's id (from task.list or a plan's result)."}
                },
                "required": ["task_id"],
            },
            output={
                "type": "object",
                "additionalProperties": True,
                "properties": {"id": _S, "name": _S, "status": _S, "capability": _S, "error": _S},
            },
            handler=_get,
        ),
    ]


PLUGIN = BuiltinPlugin(
    id="task",
    title="Tasks",
    summaries={"task": "List the user's PAI tasks and show the details of one"},
    requires=("task_manager",),
    trusted_output=("task.",),
    build=lambda deps: build_task_capabilities(deps["task_manager"]),
)
