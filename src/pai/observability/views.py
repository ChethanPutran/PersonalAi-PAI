"""Plain-dict views of planner/runtime objects for trace attributes.

A span answers "what went in, what came out, what decided it": these helpers describe a plan, a task spec, a
runtime task, an executor result or an authorization decision in a few JSON-safe fields. They never raise (a
tracing helper must not break the request) and never call anything that does I/O. Secrets are removed later by
`redact()` in the tracer, so parameters can be passed through as they are.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


def _val(x: Any) -> Any:
    return getattr(x, "value", x)


def task_spec_view(spec: Any) -> Dict[str, Any]:
    """One planned step: its id, capability, parameters and edges."""
    try:
        return {
            "id": getattr(spec, "id", None),
            "capability": getattr(spec, "capability", None),
            "parameters": dict(getattr(spec, "parameters", None) or {}),
            "depends_on": list(getattr(spec, "depends_on", None) or []),
            "type": str(_val(getattr(spec, "type", ""))),
            "preferred_device": getattr(spec, "preferred_device", None),
            "preferred_executor": getattr(spec, "preferred_executor", None),
            "timeout": getattr(spec, "timeout", None),
            "retry_count": getattr(spec, "retry_count", None),
            "requires_confirmation": getattr(spec, "requires_confirmation", None),
            "confirmation_reason": getattr(spec, "confirmation_reason", "") or None,
            "input": getattr(spec, "input", "") or None,
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {"id": getattr(spec, "id", None), "view_error": f"{type(exc).__name__}: {exc}"}


def plan_view(plan: Any) -> Dict[str, Any]:
    """The whole plan: goal, status, every task in order."""
    try:
        return {
            "id": getattr(plan, "id", None),
            "goal": getattr(plan, "goal", None),
            "status": str(_val(getattr(plan, "status", ""))),
            "metadata": dict(getattr(plan, "metadata", None) or {}),
            "verification_issues": list(getattr(plan, "verification_issues", None) or []),
            "tasks": [task_spec_view(t) for t in (getattr(plan, "tasks", None) or [])],
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {"id": getattr(plan, "id", None), "view_error": f"{type(exc).__name__}: {exc}"}


def task_view(task: Any) -> Dict[str, Any]:
    """A runtime task (what the TaskManager stores): identity, placement, parameters, state, retries, error."""
    try:
        return {
            "id": getattr(task, "id", None),
            "capability": getattr(task, "capability", None),
            "plugin": getattr(task, "plugin", None),
            "type": str(_val(getattr(task, "type", ""))),
            "status": str(_val(getattr(task, "status", ""))),
            "device_id": getattr(task, "device_id", None),
            "executor_id": getattr(task, "executor_id", None),
            "parameters": dict(getattr(task, "parameters", None) or {}),
            "retry_count": getattr(task, "retry_count", None),
            "max_retries": getattr(task, "max_retries", None),
            "idempotency_key": getattr(task, "idempotency_key", None),
            "error": getattr(task, "error", None),
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {"id": getattr(task, "id", None), "view_error": f"{type(exc).__name__}: {exc}"}


def task_result_view(result: Any) -> Optional[Dict[str, Any]]:
    """An executor's outcome: success, error, retryable, who ran it, the output."""
    if result is None:
        return None
    try:
        return {
            "success": getattr(result, "success", None),
            "error": getattr(result, "error", None),
            "retryable": getattr(result, "retryable", None),
            "executor_id": getattr(result, "executor_id", None),
            "device_id": getattr(result, "device_id", None),
            "output": getattr(result, "output", None),
            "metadata": dict(getattr(result, "metadata", None) or {}),
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {"view_error": f"{type(exc).__name__}: {exc}"}


def error_view(exc: BaseException) -> Dict[str, Any]:
    """An exception as data, for the span that failed (type, message, cause chain)."""
    chain = []
    cur: Optional[BaseException] = exc.__cause__ or exc.__context__
    while cur is not None and len(chain) < 4:
        chain.append(f"{type(cur).__name__}: {cur}")
        cur = cur.__cause__ or cur.__context__
    return {"type": type(exc).__name__, "message": str(exc), "caused_by": chain}
