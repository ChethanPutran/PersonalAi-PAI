"""One finished attempt of a runtime task as the values of a ``task_attempts`` row (pure; no I/O)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pai.tasks.failure import FailureAnalysis
from pai.tasks.models import Task, TaskResult

MAX_OUTPUT_BYTES = 256 * 1024


def _jsonable(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return str(value)


def planned_key(key: str | None) -> bool:
    """Only tasks a plan created carry a ``<request_id>:[s<N>:]<spec id>`` key; a scheduled firing's key
    (``schedule:<id>:<time>``) means something else."""
    key = key or ""
    return ":" in key and not key.startswith("schedule:")


def split_key(key: str | None) -> tuple[str | None, int]:
    """(planned step id, stage) from the idempotency key ``<request_id>:[s<N>:]<spec id>``; ``(None, 1)`` when the
    key is not a planned one. Public so views can link a task to its step in the request's plan."""
    key = key or ""
    if not planned_key(key):
        return None, 1
    rest = key.split(":", 1)[1]
    head, _, tail = rest.partition(":")
    if tail and head.startswith("s") and head[1:].isdigit():
        return tail, int(head[1:])
    return rest, 1


def _planned(task: Task) -> bool:
    return planned_key(task.idempotency_key)


def _split(task: Task) -> tuple[str | None, int]:
    return split_key(task.idempotency_key)


def request_id_of(task: Task) -> str | None:
    key = task.idempotency_key or ""
    return key.split(":", 1)[0] if _planned(task) else None


def attempt_number(task: Task) -> int:
    """Which execution of the task this is, from 0: retries and re-sends after a restart both count. With the task id it
    names one attempt, in the ``task_attempts`` rows and on the trace spans alike."""
    return task.retry_count + task.recovery_count


def attempt_values(
    task: Task, result: TaskResult | None, status: str, analysis: FailureAnalysis | None = None
) -> dict[str, Any] | None:
    """Column values for one finished attempt, or None when the task has no request id to hang it on (a task that
    did not come from a plan, e.g. created directly through the API)."""
    request_id = request_id_of(task)
    if request_id is None:
        return None
    spec_id, stage = _split(task)
    output = _jsonable(result.output) if result is not None and result.output is not None else None
    encoded = json.dumps(output, sort_keys=True) if output is not None else ""
    digest = hashlib.sha256(encoded.encode()).hexdigest() if output is not None else None
    too_big = len(encoded.encode()) > MAX_OUTPUT_BYTES
    return {
        "task_id": task.id,
        "request_id": request_id,
        "spec_id": spec_id,
        "stage": stage,
        "user_id": task.user_id,
        "capability": task.capability,
        "attempt": attempt_number(task),
        "status": status,
        "failure_class": analysis.failure_class.value if analysis else None,
        "may_have_run": bool(analysis and analysis.may_have_run),
        "error": (task.error or (result.error if result else None) or None) if status == "failed" else None,
        "executor_id": task.executor_id,
        "device_id": task.device_id,
        "output": None if too_big else output,
        "output_hash": digest,
        "output_bytes": len(encoded.encode()),
        "output_truncated": too_big,
        "started_at": task.started_at,
    }
