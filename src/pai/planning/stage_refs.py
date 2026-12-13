"""What a later stage may reference from the stages before it (staged planning + task references).

Stage N+1 is planned from a bounded text digest of what stage N returned, so a long value (a listing of 200 files) is
cut. A plan may instead pass the value on with ``{"$ref": {"task": "s1_task_1", "path": "/entries/0"}}``. Step ids repeat
across stages (every plan numbers its steps task_1, task_2 ...), so a step of an earlier stage is named by its stage:
``s<stage>_<step id>``. Pure functions; the scheduler resolves the references (``DAGScheduler.execute(context_outputs=)``)
with the same rules as inside one plan (the producer's capability decides what its value may feed, untrusted outputs
taint their consumers).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

_NOT_REFERENCEABLE = ("chat.", "plan.")  # replies and markers produce nothing a later step could use


def stage_label(entry: Mapping[str, Any]) -> str | None:
    """``s<stage>_<step id>`` for a result entry that knows its stage and its step, else None."""
    stage, step = entry.get("stage"), entry.get("spec_id")
    if isinstance(stage, int) and not isinstance(stage, bool) and stage >= 1 and step:
        return f"s{stage}_{step}"
    return None


def prior_outputs_for_next_stage(results: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """label -> what the next stage's scheduler needs to resolve a reference to that step: the output, the capability
    (it decides what the value may feed), the runtime task and the device (a file handle is bound to its device).
    Only steps that finished, of a known stage, with an output; never replies or markers."""
    out: dict[str, dict[str, Any]] = {}
    for r in results:
        if not isinstance(r, Mapping):
            continue
        label = stage_label(r)
        cap = str(r.get("capability") or "")
        if label is None or cap.startswith(_NOT_REFERENCEABLE):
            continue
        if (
            r.get("success") is False
            or r.get("status") in ("failed", "skipped", "cancelled")
            or r.get("output") is None
        ):
            continue
        out[label] = {
            "output": r["output"],
            "capability": cap,
            "device_id": r.get("device_id"),
            "task_id": r.get("task_id"),
        }
    return out


def prior_task_map(prior: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """label -> capability: what the planner is told it may reference (and what the validators check against)."""
    return {label: str(v.get("capability") or "") for label, v in prior.items()}
