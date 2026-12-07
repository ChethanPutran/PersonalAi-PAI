"""Watches API (the app's view of what is being watched). Creating one is done by asking PAI (watch.create)."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from pai.api.dependencies import get_current_user
from pai.app_context import PAIAppContext, get_app_context
from pai.security.audit.models import AuditEventType

router = APIRouter(prefix="/watches", tags=["watches"])


def _service(context: PAIAppContext):
    if getattr(context, "watches", None) is None:
        raise HTTPException(503, "watching is not available on this server")
    return context.watches


@router.get("")
async def list_watches(active_only: bool = False, user_id: str = Depends(get_current_user),
                       context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    return {"watches": _service(context).list(user_id, active_only=active_only)}


@router.get("/{watch_id}")
async def get_watch(watch_id: str, user_id: str = Depends(get_current_user),
                    context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    try:
        return _service(context).get(user_id, watch_id)
    except KeyError:
        raise HTTPException(404, "watch not found") from None


class FailureContextBody(BaseModel):
    enabled: bool
    lines: int = Field(default=20, ge=1, le=50)


@router.get("/{watch_id}/failure-context")
async def get_failure_context(watch_id: str, user_id: str = Depends(get_current_user),
                              context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    """The saved last lines of a failed job (owner only, deleted after the server's retention). Only the app reads this."""
    try:
        return _service(context).failure_context(user_id, watch_id)
    except KeyError:
        raise HTTPException(404, "watch not found") from None


@router.put("/{watch_id}/failure-context")
async def set_failure_context(watch_id: str, body: FailureContextBody, user_id: str = Depends(get_current_user),
                              context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    """Turn 'keep the last lines if it fails' on or off for one running watch. The user's choice, never the planner's."""
    try:
        view = await _service(context).set_failure_context(user_id, watch_id, enabled=body.enabled, lines=body.lines)
        context.orchestrator.security_manager.audit_logger.record(
            AuditEventType.WATCH_FAILURE_CONTEXT_CHANGED, user_id=user_id, device_id=view["device_id"], allowed=True,
            reason="failure context switch changed", metadata={"watch_id": watch_id, "enabled": body.enabled,
                                                                "lines": body.lines})
        return view
    except KeyError:
        raise HTTPException(404, "watch not found") from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/{watch_id}/stop")
async def stop_watch(watch_id: str, user_id: str = Depends(get_current_user),
                     context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    try:
        return await _service(context).stop(user_id, watch_id)
    except KeyError:
        raise HTTPException(404, "watch not found") from None


@router.delete("/{watch_id}", status_code=204, response_class=Response)
async def delete_watch(watch_id: str, user_id: str = Depends(get_current_user),
                       context: PAIAppContext = Depends(get_app_context)) -> Response:
    try:
        await _service(context).forget(user_id, watch_id)
    except KeyError:
        raise HTTPException(404, "watch not found") from None
    return Response(status_code=204)
