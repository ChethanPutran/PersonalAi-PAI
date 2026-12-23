"""The stored record of each plan a request runs (moved here by PAI-ORCH-037 step 5).

Resume and "try again" decide from these records. Writing one is bookkeeping: it never fails the request, and without a
repository (``repo`` is None) nothing is written.
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.outcome_check import failure_classes_of
from pai.planning.models import Plan
from pai.plans.record import plan_row


async def record_started(repo: Any, plan: Any, context: ExecutionContext, stage: int) -> None:
    """Save the plan as running."""
    if repo is None or not isinstance(plan, Plan):
        return
    try:
        meta = plan.metadata or {}
        await repo.create(
            plan_row(
                plan,
                goal_id=meta.get("goal_id") or context.request_id,
                user_id=context.user_id,
                session_id=context.session_id,
                stage=stage,
                parent_plan_id=meta.get("parent_plan_id"),
                version=int(meta.get("version") or 1),
                kind=meta.get("kind") or ("initial" if stage <= 1 else "stage"),
                request_id=context.request_id,
                origin=getattr(context.origin, "value", context.origin),
            )
        )
    except Exception as exc:  # noqa: BLE001 - bookkeeping must never fail the request
        logger.warning("Could not record plan {}: {}", plan.id, exc)


async def record_ended(repo: Any, plan_id: str, status: str, result: dict[str, Any] | None) -> None:
    """Close the plan's record with its status and what came of it."""
    if repo is None:
        return
    try:
        outcome: dict[str, Any] | None = (
            None
            if result is None
            else {"completed": list(result.get("completed") or []), "failed": list(result.get("failed") or [])}
        )
        if outcome is not None and result is not None:
            # What "try again" decides from (PAI-ORCH-035 4.3): the class of each failed step, and the outcome check.
            classes = failure_classes_of(result.get("results") or [])
            if classes:
                outcome["failure_classes"] = classes
            if result.get("goal_met"):
                outcome["goal_met"] = result["goal_met"]
                not_done = [
                    v.get("reason")
                    for v in (result.get("outcome_check") or {}).get("verdicts") or []
                    if isinstance(v, dict) and v.get("verdict") == "not_done"
                ]
                if not_done:
                    outcome["not_done"] = not_done
        await repo.set_status(plan_id, status, outcome)
    except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
        logger.warning("Could not close the record of plan {}: {}", plan_id, exc)


async def interrupt_running(repo: Any) -> list[str]:
    """At startup a plan still marked running belongs to a process that no longer exists. Returns their ids."""
    if repo is None:
        return []
    try:
        ids: list[str] = await repo.interrupt_live()
        if ids:
            logger.warning("{} plan(s) were running when the server stopped: marked interrupted", len(ids))
        return ids
    except Exception as exc:  # noqa: BLE001 - boundary: logged, request continues
        logger.warning("Could not sweep interrupted plans: {}", exc)
        return []
