"""Tell the user when a step that had failed as "may have run" turned out to have completed (a device answered late).

``TaskManager.accept_late_result`` moves such a task FAILED -> COMPLETED. The plan around it has already reported: steps
that depended on it were skipped and the reply said it failed. Nothing is restarted automatically (that would act without
anyone asking), so the session gets a short assistant message naming the step and the steps that never ran, and the
user can ask for them again. Pure helpers plus one small async function; best effort, never raises.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from loguru import logger

from pai.tasks.attempts import _split, request_id_of
from pai.tasks.models import Task

_MAX_SKIPPED_NAMES = 6  # steps named in the notice; the rest are counted


def dependents_not_run(steps: Sequence[dict[str, Any]], spec_id: str, completed: Sequence[str]) -> list[dict[str, Any]]:
    """Steps that depend (directly or through others) on ``spec_id`` and are not recorded as completed, plan order."""
    done = set(completed or [])
    blocked = {spec_id}
    changed = True
    while changed:
        changed = False
        for s in steps:
            if s.get("id") not in blocked and set(s.get("depends_on") or []) & blocked:
                blocked.add(s["id"])
                changed = True
    return [
        s
        for s in steps
        if s.get("id") in blocked
        and s.get("id") != spec_id
        and s.get("id") not in done
        and not str(s.get("capability") or "").startswith("chat.")
    ]


def notice_text(task_name: str, skipped: Sequence[dict[str, Any]]) -> str:
    text = (
        f'Update: "{task_name}" did run on the device after all. The connection dropped before its result '
        f"arrived, so I reported it as failed."
    )
    if skipped:
        names = ", ".join(f'"{s.get("name") or s.get("id")}"' for s in skipped[:_MAX_SKIPPED_NAMES])
        more = f" and {len(skipped) - _MAX_SKIPPED_NAMES} more" if len(skipped) > _MAX_SKIPPED_NAMES else ""
        text += (
            f" These steps depended on it and did not run: {names}{more}. "
            f"Ask me again if you still want them; I did not restart anything on my own."
        )
    return text


async def build_notice(task: Task, plan_repo: Any) -> tuple[str, str | None, str] | None:
    """(session id, plan id, message) for a reconciled task, or None when there is nothing to say (no session)."""
    session_id = task.session_id
    if not session_id:
        return None
    spec_id, stage = _split(task)
    plan_id: str | None = None
    skipped: list[dict[str, Any]] = []
    request_id = request_id_of(task)
    if plan_repo is not None and request_id and spec_id:
        try:
            rows = await plan_repo.list_for_goal(request_id, user_id=task.user_id)
            row = next(
                (
                    r
                    for r in rows
                    if int(r.get("stage") or 1) == stage and any(s.get("id") == spec_id for s in r.get("tasks") or [])
                ),
                None,
            )
            if row is not None:
                plan_id = row.get("id")
                skipped = dependents_not_run(
                    row.get("tasks") or [], spec_id, (row.get("outcome") or {}).get("completed") or []
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not look up the plan of reconciled task {}: {}", task.id, exc)
    return session_id, plan_id, notice_text(task.name or spec_id or task.capability or "a step", skipped)
