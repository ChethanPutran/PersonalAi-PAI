"""Plain-dict views of planner/runtime objects for trace attributes.

A span answers "what went in, what came out, what decided it": these helpers describe a plan, a task spec, a
runtime task, an executor result or an authorization decision in a few JSON-safe fields. They never raise (a
tracing helper must not break the request) and never call anything that does I/O. Secrets are removed later by
`redact()` in the tracer, so parameters can be passed through as they are.
"""

from __future__ import annotations

from typing import Any

from pai.tasks.values import describe_output
from pai_trace.code_refs import code_refs, origin_text
from pai_trace.redact import redact, truncate
from pai_trace.sensitive import mask_parameters, mask_result, result_capture_mode, result_is_sensitive

MAX_CAUSE_CHAIN = 4
MAX_PASSED_CHARS = 1000  # of one text among the values a step got: the span of the step it came from has all of it


def _val(x: Any) -> Any:
    return getattr(x, "value", x)


def task_spec_view(spec: Any) -> dict[str, Any]:
    """One planned step: its id, capability, parameters and edges."""
    try:
        view = {
            "id": getattr(spec, "id", None),
            "capability": getattr(spec, "capability", None),
            "parameters": mask_parameters(
                getattr(spec, "capability", None), dict(getattr(spec, "parameters", None) or {})
            ),
            "depends_on": list(getattr(spec, "depends_on", None) or []),
            "type": str(_val(getattr(spec, "type", ""))),
            "preferred_device": getattr(spec, "preferred_device", None),
            "preferred_executor": getattr(spec, "preferred_executor", None),
            "timeout": getattr(spec, "timeout", None),
            "retry_count": getattr(spec, "retry_count", None),
            "requires_confirmation": getattr(spec, "requires_confirmation", None),
            # `requires_confirmation` is only a seed (False at plan time). This says what the manifest declares; whether
            # the user is really asked is decided at run time (the `task.confirm` span).
            "manifest_asks": bool((getattr(spec, "metadata", None) or {}).get("manifest_asks")) or None,
            "confirmation_reason": getattr(spec, "confirmation_reason", "") or None,
            "input": getattr(spec, "input", "") or None,
        }
        foreach = getattr(spec, "foreach", None)
        if foreach is not None:  # a step that runs once per item: which list (planning/foreach.py)
            view["foreach"] = foreach.model_dump(exclude_none=True)
        return view
    except Exception as exc:  # noqa: BLE001 - defensive  # pragma: no cover
        return {"id": getattr(spec, "id", None), "view_error": f"{type(exc).__name__}: {exc}"}


def passed_values_view(capability: str | None, values: dict[str, Any]) -> dict[str, Any] | None:
    """The values a script worked out for a step, or ``None`` when they may not be kept.

    They come from the results of earlier steps, so only ``tracing.tool_results: full`` (development) keeps them."""
    if result_capture_mode() != "full":
        return None
    shown: dict[str, Any] = truncate(redact(mask_parameters(capability, dict(values))), MAX_PASSED_CHARS)
    return shown


def plan_view(plan: Any) -> dict[str, Any]:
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
    except Exception as exc:  # noqa: BLE001 - defensive  # pragma: no cover
        return {"id": getattr(plan, "id", None), "view_error": f"{type(exc).__name__}: {exc}"}


def task_view(task: Any) -> dict[str, Any]:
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
            "parameters": mask_parameters(
                getattr(task, "capability", None), dict(getattr(task, "parameters", None) or {})
            ),
            "retry_count": getattr(task, "retry_count", None),
            "max_retries": getattr(task, "max_retries", None),
            "idempotency_key": getattr(task, "idempotency_key", None),
            "error": getattr(task, "error", None),
        }
    except Exception as exc:  # noqa: BLE001 - defensive  # pragma: no cover
        return {"id": getattr(task, "id", None), "view_error": f"{type(exc).__name__}: {exc}"}


def _output_descriptor(capability: str | None, output: Any) -> dict[str, Any]:
    """Kind / size / sha256 of an output, never the output (empty values of a sensitive capability stay described)."""
    empty = output is None or (isinstance(output, (str, dict, list)) and len(output) == 0)
    return describe_output(output, sensitive=result_is_sensitive(capability) and not empty).to_dict()


def task_result_view(result: Any, capability: str | None = None) -> dict[str, Any] | None:
    """An executor's outcome: success, error, retryable, who ran it, the output (masked if the capability says so)."""
    if result is None:
        return None
    try:
        return {
            "success": getattr(result, "success", None),
            "error": getattr(result, "error", None),
            "retryable": getattr(result, "retryable", None),
            "executor_id": getattr(result, "executor_id", None),
            "device_id": getattr(result, "device_id", None),
            "output": mask_result(capability, getattr(result, "output", None)),
            "output_descriptor": _output_descriptor(capability, getattr(result, "output", None)),
            "metadata": dict(getattr(result, "metadata", None) or {}),
        }
    except Exception as exc:  # noqa: BLE001 - defensive  # pragma: no cover
        return {"view_error": f"{type(exc).__name__}: {exc}"}


def error_view(exc: BaseException) -> dict[str, Any]:
    """An exception as data, for the span that failed (type, message, cause chain)."""
    chain: list[str] = []
    cur: BaseException | None = exc.__cause__ or exc.__context__
    while cur is not None and len(chain) < MAX_CAUSE_CHAIN:
        chain.append(f"{type(cur).__name__}: {cur}")
        cur = cur.__cause__ or cur.__context__
    refs = code_refs(exc)
    out: dict[str, Any] = {"type": type(exc).__name__, "message": str(exc), "caused_by": chain}
    if refs:
        # Where in PAI's source it was raised (repo-relative, `read_source` form); never source text or values.
        out["origin"] = origin_text(refs)
        out["code_refs"] = refs
    return out


def result_entries_view(entries: Any, capabilities: dict[str, str] | None = None) -> Any:
    """Per-task result dicts of a plan, with each capability's sensitive output hidden.

    The capability comes from the entry itself or, failing that, from `capabilities` ({task_id: capability}).
    """
    if not isinstance(entries, list):
        return entries
    out = []
    for e in entries:
        if not isinstance(e, dict):
            out.append(e)
            continue
        cap = e.get("capability") or (capabilities or {}).get(e.get("task_id"))
        e = dict(e)
        if "output" in e:
            e["output_descriptor"] = _output_descriptor(cap, e["output"])
        for key in ("output", "result"):
            if key in e:
                e[key] = mask_result(cap, e[key])
        out.append(e)
    return out
