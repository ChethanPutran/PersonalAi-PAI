"""Updates: the signed-manifest relay for devices, and admin controls for the backend's own updater.

The relay never signs or edits anything: it hands out the bytes the backend itself verified, and every client
verifies the Ed25519 signature again, so a compromised relay (or network) can at worst withhold updates.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from pai.api.dependencies import get_current_admin, get_current_user
from pai.app_context import PAIAppContext, get_app_context
from pai.updates.service import UpdateService
from pai_update.errors import UpdateError
from pai_update.versioning import Channel

router = APIRouter(prefix="/updates", tags=["updates"])


def _service(context: PAIAppContext) -> UpdateService:
    svc = getattr(context, "updates", None)
    if svc is None:
        raise HTTPException(503, detail={"code": "updates_unavailable", "message": "the update service is not running"})
    return svc


def _fail(exc: UpdateError) -> HTTPException:
    return HTTPException(502 if exc.code in ("download_failed", "bad_manifest") else 409,
                         detail={"code": exc.code, "message": str(exc)})


class ComponentRequest(BaseModel):
    component: str


@router.get("/manifest")
async def signed_manifest(channel: Channel = Query(Channel.STABLE), _user: str = Depends(get_current_user),
                          context: PAIAppContext = Depends(get_app_context)) -> Response:
    svc = _service(context)
    if not svc.config.relay_manifests:
        raise HTTPException(404, detail={"code": "relay_disabled", "message": "this server does not relay manifests"})
    try:
        raw = await svc.relay(channel)
    except UpdateError as exc:
        raise _fail(exc) from exc
    return Response(content=raw, media_type="application/json", headers={"Cache-Control": "private, max-age=60"})


@router.get("/status")
async def update_status(_admin: str = Depends(get_current_admin),
                        context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    return await _service(context).status()


@router.post("/check")
async def check_now(admin_id: str = Depends(get_current_admin),
                    context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    try:
        return await _service(context).check(admin_id)
    except UpdateError as exc:
        raise _fail(exc) from exc


@router.post("/install")
async def install_now(body: ComponentRequest, admin_id: str = Depends(get_current_admin),
                      context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    try:
        return await _service(context).install(admin_id, body.component)
    except UpdateError as exc:
        raise _fail(exc) from exc


@router.post("/rollback")
async def rollback_now(body: ComponentRequest, admin_id: str = Depends(get_current_admin),
                       context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    try:
        ok = await _service(context).rollback(admin_id, body.component)
    except UpdateError as exc:
        raise _fail(exc) from exc
    if not ok:
        raise HTTPException(409, detail={"code": "nothing_to_roll_back",
                                         "message": f"{body.component} has no previous version to return to"})
    return {"component": body.component, "rolled_back": True}
