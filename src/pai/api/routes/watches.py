"""Watches API (the app's view of what is being watched). Creating one is done by asking PAI (watch.create)."""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Response

from pai.api.dependencies import get_current_user
from pai.app_context import PAIAppContext, get_app_context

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
