"""Turning a ``Plan`` into the JSON a ``plans`` row keeps (and the other way round for the planned steps).

Only the strategy is stored: the goal text, the steps (id, capability, parameters, dependencies, limits) and the
planner's own metadata. NOT the planning context (conversation history, recalled memory, device lists): that is large,
private and not needed to understand or resume the plan. Parameters are stored like the ``tasks`` table already
stores them (a step's parameters are what the user would be asked to approve).
"""

from __future__ import annotations

import json
from typing import Any

from pai.planning.models import ForeachSpec, Plan, ScriptCall, TaskSpec

MAX_TASKS_JSON_BYTES = 512 * 1024


def _jsonable(value: Any) -> Any:
    """Round-trip through JSON so sets, enums and paths become plain values (never raises)."""
    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return str(value)


def spec_record(spec: TaskSpec) -> dict[str, Any]:
    """One planned step as a plain dict. Unlike ``TaskSpec.to_dict`` it keeps ``input`` and ``retryable``, which a
    step needs to be run again later; ``requires_confirmation`` is left out on purpose: the confirmation gate is
    decided at run time from the manifest and the user's grants, never from stored data."""
    record: dict[str, Any] = _jsonable(
        {
            "id": spec.id,
            "name": spec.name,
            "input": spec.input,
            "type": getattr(spec.type, "value", spec.type),
            "capability": spec.capability,
            "parameters": spec.parameters or {},
            "depends_on": list(spec.depends_on or []),
            "preferred_executor": spec.preferred_executor,
            "preferred_device": spec.preferred_device,
            "timeout": spec.timeout,
            "retry_count": spec.retry_count,
            "retryable": spec.retryable,
            "metadata": spec.metadata or {},
        }
    )
    if spec.foreach is not None:  # only when set: a plan without fan-out keeps its stored shape
        record["foreach"] = spec.foreach.model_dump(exclude_none=True)
    if spec.script is not None:
        record["script"] = spec.script.model_dump(mode="json")
    if spec.after:
        record["after"] = list(spec.after)
    return record


def spec_from_record(rec: dict[str, Any]) -> TaskSpec:
    """Inverse of ``spec_record``. ``requires_confirmation`` stays False (see above)."""
    return TaskSpec(
        id=rec["id"],
        name=rec.get("name") or rec["id"],
        input=rec.get("input", ""),
        type=rec["type"],
        capability=rec.get("capability"),
        parameters=dict(rec.get("parameters") or {}),
        depends_on=list(rec.get("depends_on") or []),
        preferred_executor=rec.get("preferred_executor"),
        preferred_device=rec.get("preferred_device"),
        timeout=rec.get("timeout", 10),
        retry_count=int(rec.get("retry_count", 3)),
        retryable=rec.get("retryable", True),
        metadata=dict(rec.get("metadata") or {}),
        foreach=ForeachSpec.model_validate(rec["foreach"]) if rec.get("foreach") else None,
        script=ScriptCall.model_validate(rec["script"]) if rec.get("script") else None,
        after=list(rec.get("after") or []),
    )


def plan_row(
    plan: Plan,
    *,
    goal_id: str,
    user_id: str | None,
    session_id: str | None,
    stage: int = 1,
    parent_plan_id: str | None = None,
    version: int = 1,
    kind: str = "initial",
    status: str = "executing",
    request_id: str | None = None,
    origin: str | None = None,
) -> dict[str, Any]:
    """The column values for a new ``plans`` row. ``request_id`` is the run that executes it (it differs from
    ``goal_id`` for a resumed plan, whose attempts are filed under its own request id) and is kept in ``extra``."""
    tasks: list[dict[str, Any]] = [spec_record(t) for t in plan.tasks]
    extra: dict[str, Any] = _jsonable(plan.metadata or {})
    if request_id:
        extra["request_id"] = request_id
    if origin:
        extra["origin"] = origin  # who asked (user_direct, voice, agent_autonomous...): auto-resume reads it
    if len(json.dumps(tasks)) > MAX_TASKS_JSON_BYTES:
        tasks, extra = [], {**extra, "tasks_truncated": True}  # too big to keep: it cannot be resumed
    return {
        "id": plan.id,
        "goal_id": goal_id,
        "user_id": user_id,
        "session_id": session_id,
        "parent_plan_id": parent_plan_id,
        "version": version,
        "stage": stage,
        "kind": kind,
        "status": status,
        "goal": (plan.goal or "")[:4000],
        "tasks": tasks,
        "extra": extra,
    }
