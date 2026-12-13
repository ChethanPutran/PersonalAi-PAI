"""Plans API: the caller's own persisted plans (what the planner decided for a request, stage by stage, and how it
ended). Read-only; someone else's plan is always 404. A plan whose status is ``interrupted`` was running when the
server stopped."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from loguru import logger

from pai.api.dependencies import get_current_user, get_source_device_id
from pai.app_context import PAIAppContext, get_app_context
from pai.plans.resume import PlanResumeError
from pai.plans.timeline import build_timeline

if TYPE_CHECKING:
    pass

router = APIRouter(prefix="/plans", tags=["plans"])


def _repo(context: PAIAppContext) -> Any:
    repo = getattr(context.orchestrator, "plan_repo", None)
    if repo is None:
        raise HTTPException(503, "plans are not recorded on this server")
    return repo


@router.get("")
async def list_plans(
    status: str | None = Query(None, max_length=16),
    goal_id: str | None = Query(None, max_length=128),
    limit: int = Query(50, ge=1, le=200),
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """The caller's plans, newest first; `goal_id` (the request id) lists the stages of one request in order."""
    repo = _repo(context)
    plans = await (
        repo.list_for_goal(goal_id, user_id=user_id)
        if goal_id
        else repo.list_recent(user_id, status=status, limit=limit)
    )
    return {"plans": plans, "count": len(plans)}


@router.get("/{goal_id}/timeline")
async def plan_timeline(
    goal_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """One request (`goal_id` = request id) as an ordered history: each plan (stage / replacement), its steps and what
    each did. Read-only; step parameters are not included. 404 when the caller has no plan for it."""
    plans = await _repo(context).list_for_goal(goal_id, user_id=user_id)
    if not plans:
        raise HTTPException(404, "request not found")
    return {"goal_id": goal_id, **build_timeline(plans)}


@router.get("/{plan_id}")
async def get_plan(
    plan_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    plan = await _repo(context).get(plan_id, user_id=user_id)
    if plan is None:
        raise HTTPException(404, "plan not found")
    return plan


@router.post("/{plan_id}/cancel")
async def cancel_plan(
    plan_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """Cancel the whole request this plan belongs to while it runs (pending steps never start, running steps are told
    to stop, no next stage or replacement plan). 404 unknown / someone else's / no live run; 409 the plan already ended."""
    plan = await _repo(context).get(plan_id, user_id=user_id)
    if plan is None:
        raise HTTPException(404, "plan not found")
    if plan["status"] not in ("created", "executing"):
        raise HTTPException(
            409, detail={"code": "plan_not_running", "message": f"This plan is already {plan['status']}."}
        )
    try:
        res = await context.orchestrator.cancel_request(plan["goal_id"], user_id=user_id)
    except PermissionError as exc:
        raise HTTPException(404, "plan not found") from exc
    if res is None:
        raise HTTPException(404, detail={"code": "no_live_run", "message": "Nothing is running for this plan."})
    return {"plan_id": plan_id, "request_id": plan["goal_id"], **res.model_dump(exclude={"request_id"})}


@router.post("/{plan_id}/resume", status_code=202)
async def resume_plan(
    plan_id: str,
    user_id: str = Depends(get_current_user),
    source_device_id: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Run what is left of a plan that was ``interrupted`` (the server stopped while it ran).

    Steps that already completed keep their stored output and are not run again; every other step goes through
    authorization and the approval dialog exactly like a new request (nothing approved before the restart carries
    over, and the user still decides every risky step). The answer is immediate (202); the reply is added to the
    plan's chat session when the run ends. 404 unknown / someone else's, 409 not interrupted, already taken or its
    steps were not kept."""
    orchestrator = context.orchestrator
    try:
        job = await orchestrator.prepare_resume(plan_id=plan_id, user_id=user_id, source_device_id=source_device_id)
    except PlanResumeError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from exc

    async def finished(done_job: Any, outcome: Any) -> None:
        """Put the outcome in the plan's chat session, the way the chat route does."""
        from pai.api.routes.chat import _format_chat_message  # local: the chat module imports this app context

        try:
            if isinstance(outcome, BaseException):
                status, message = "failed", f"Resuming the plan failed: {outcome}"
            else:
                status = outcome.get("status", "unknown")
                message = _format_chat_message(
                    goal=done_job.row["goal"],
                    status=status,
                    results=list(outcome.get("results") or []),
                    failed=list(outcome.get("failed") or []),
                )
            if done_job.row.get("session_id"):
                # Its own session that COMMITS: the orchestrator's chat repository (a session factory) only reads;
                # nothing it flushes is ever committed (the chat route commits its own session the same way).
                from pai.storage.repositories.chat import ChatRepository

                async with context.database.session() as db_session:
                    await ChatRepository(db_session).append_message(
                        done_job.row["session_id"],
                        "assistant",
                        message,
                        plan_id=done_job.plan.id,
                        status=status,
                        metadata={"resumed_from": done_job.row["id"], "reused": sorted(done_job.prior)},
                    )
                    await db_session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not store the reply of resumed plan {}: {}", done_job.plan.id, exc)

    orchestrator.spawn_resume(job, finished)
    return {
        "status": "resuming",
        "plan_id": job.plan.id,
        "resumed_from": plan_id,
        "request_id": job.context.request_id,
        "session_id": job.row.get("session_id"),
        "reused": sorted(job.prior),
        "remaining": [s.id for s in job.specs if s.id not in job.prior],
    }
