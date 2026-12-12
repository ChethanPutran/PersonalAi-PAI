"""Plans API: the caller's own persisted plans (what the planner decided for a request, stage by stage, and how it
ended). Read-only; someone else's plan is always 404. A plan whose status is ``interrupted`` was running when the
server stopped."""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from pai.api.dependencies import get_current_user
from pai.app_context import PAIAppContext, get_app_context

router = APIRouter(prefix="/plans", tags=["plans"])


def _repo(context: PAIAppContext):
    repo = getattr(context.orchestrator, "plan_repo", None)
    if repo is None:
        raise HTTPException(503, "plans are not recorded on this server")
    return repo


@router.get("")
async def list_plans(status: Optional[str] = Query(None, max_length=16), goal_id: Optional[str] = Query(None, max_length=128),
                     limit: int = Query(50, ge=1, le=200), user_id: str = Depends(get_current_user),
                     context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    """The caller's plans, newest first; `goal_id` (the request id) lists the stages of one request in order."""
    repo = _repo(context)
    plans = await (repo.list_for_goal(goal_id, user_id=user_id) if goal_id
                   else repo.list_recent(user_id, status=status, limit=limit))
    return {"plans": plans, "count": len(plans)}


@router.get("/{plan_id}")
async def get_plan(plan_id: str, user_id: str = Depends(get_current_user),
                   context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    plan = await _repo(context).get(plan_id, user_id=user_id)
    if plan is None:
        raise HTTPException(404, "plan not found")
    return plan
