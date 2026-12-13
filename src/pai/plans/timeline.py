"""One request as a readable history: every plan the planner made for it (stages, replacements) and what each step did.

Built from the stored plans only (read-only, no model, no execution). Step parameters are NOT shown: they can hold
private text and the plan view already returns them to the owner; a timeline is for "what happened, in what order".
"""

from __future__ import annotations

from typing import Any

_KIND_TEXT = {"initial": "Planned", "stage": "Planned the next stage", "replan": "Re-planned after a failure"}


def _step_status(plan_status: str, step_id: str, outcome: dict[str, Any]) -> str:
    if step_id in (outcome.get("completed") or []):
        return "completed"
    if step_id in (outcome.get("failed") or []):
        return "failed"
    if plan_status in ("created", "executing"):
        return "pending"
    if plan_status == "completed":
        return "completed"  # an outcome without lists (older rows): the plan finished, so did its steps
    return {"cancelled": "cancelled", "interrupted": "interrupted", "superseded": "superseded"}.get(
        plan_status, "not_run"
    )


def build_timeline(plans: list[dict[str, Any]]) -> dict[str, Any]:
    """`plans` are the views of one goal (`PlanRepository.list_for_goal`, oldest first)."""
    plans = sorted(plans, key=lambda p: (p.get("created_at") or 0, p.get("stage") or 0))
    stages: list[dict[str, Any]] = []
    for p in plans:
        outcome = p.get("outcome") or {}
        steps = [
            {
                "id": t.get("id"),
                "name": t.get("name"),
                "capability": t.get("capability"),
                "depends_on": list(t.get("depends_on") or []),
                "status": _step_status(p.get("status") or "", str(t.get("id")), outcome),
            }
            for t in (p.get("tasks") or [])
        ]
        stages.append(
            {
                "plan_id": p.get("id"),
                "stage": p.get("stage"),
                "version": p.get("version"),
                "kind": p.get("kind"),
                "title": _KIND_TEXT.get(p.get("kind") or "", "Planned"),
                "goal": p.get("goal"),
                "status": p.get("status"),
                "started_at": p.get("created_at"),
                "ended_at": p.get("updated_at") if p.get("status") not in ("created", "executing") else None,
                "steps": steps,
            }
        )
    last = stages[-1]["status"] if stages else None
    done = [s for st in stages for s in st["steps"] if s["status"] == "completed"]
    failed = [s for st in stages for s in st["steps"] if s["status"] == "failed"]
    return {"stages": stages, "status": last, "steps_completed": len(done), "steps_failed": len(failed)}
