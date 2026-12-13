"""The user's PAI-managed cloud server (see ``pai.managed_servers``): one per user, created in the app or on the web.

    GET    /servers/options     sizes, defaults and limits for the create form
    GET    /servers/me          the user's server (or null)
    POST   /servers             create it (202; progress is pushed as ``managed_server.update`` frames)
    PATCH  /servers/me          rename / change the auto-stop time
    POST   /servers/me/start | /stop
    DELETE /servers/me          remove it, its files and its device (202)
    GET    /servers/me/logs     last lines of the container's output (owner only)
    GET    /servers/admin/all   every user's server + the sandbox runtime in use (admin)
    POST   /servers/admin/{id}/stop            stop one (admin)
    PUT    /servers/admin/{id}/hours-limit     this account's monthly server hours (null = default)
    DELETE /servers/admin/{id}  remove one

The device's own switches (remote install / invoke, terminal, log streaming) are changed through the usual
``/devices/{id}/...`` routes; here they are only chosen once, at creation.
"""

from __future__ import annotations

from typing import Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from pai.api.dependencies import get_current_admin, get_current_user
from pai.app_context import PAIAppContext, get_app_context
from pai.managed_servers.service import ManagedServerError, ManagedServerService, ServerSwitches
from pai.security.audit.models import AuditEventType

router = APIRouter(prefix="/servers", tags=["servers"])


def _service(context: PAIAppContext) -> Any:
    svc = getattr(context, "managed_servers", None)
    if svc is None or not svc.config.enabled:
        raise HTTPException(
            503, detail={"code": "managed_servers_disabled", "message": "Cloud servers are not available on this PAI."}
        )
    return svc


def _raise(exc: ManagedServerError) -> NoReturn:
    raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message}) from None


def _audit(context: PAIAppContext, user_id: str, server: dict[str, Any] | None, action: str, **meta: Any) -> None:
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.MANAGED_SERVER_CHANGED,
        user_id=user_id,
        device_id=(server or {}).get("device_id"),
        allowed=True,
        reason=f"cloud server {action}",
        metadata={"action": action, "server_id": (server or {}).get("id"), **meta},
    )


class AgentSettingsBody(BaseModel):
    """What the owner chooses for the device agent in the container: the log level only (unset = INFO). Paths,
    timings and the rest are not the owner's to set. Applied when the server starts, so a change to a running server
    takes effect at its next start. Any other field is refused (422)."""

    model_config = ConfigDict(extra="forbid")
    log_level: str | None = Field(default=None, max_length=8)  # DEBUG | INFO | WARNING | ERROR


class CreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    preset: str | None = Field(default=None, max_length=32)
    idle_timeout_minutes: int | None = Field(default=None, ge=1, le=100000)
    # what the owner lets happen on the server (the same switches as on any device); terminal and logs stay off by default
    allow_remote_install: bool = True
    allow_remote_invoke: bool = True
    allow_terminal: bool = False
    allow_log_streaming: bool = False
    agent_settings: AgentSettingsBody | None = None


class UpdateBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    idle_timeout_minutes: int | None = Field(default=None, ge=1, le=100000)
    agent_settings: AgentSettingsBody | None = None


@router.get("/options")
async def options(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = getattr(context, "managed_servers", None)
    if svc is None or not svc.config.enabled:
        return {"enabled": False}
    cfg = svc.config
    return {
        "enabled": True,
        "default_preset": cfg.default_preset,
        "presets": {name: p.model_dump() for name, p in cfg.presets.items()},
        "idle_timeout": {"default": cfg.default_idle_timeout_minutes, "min": 5, "max": cfg.max_idle_timeout_minutes},
        "defaults": {
            "allow_remote_install": True,
            "allow_remote_invoke": True,
            "allow_terminal": False,
            "allow_log_streaming": False,
        },
    }


@router.get("/me")
async def get_my_server(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = getattr(context, "managed_servers", None)
    if svc is None or not svc.config.enabled:
        return {"enabled": False, "server": None}
    return {"enabled": True, "server": await svc.get(user_id)}


@router.post("", status_code=202)
async def create_server(
    body: CreateBody, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = _service(context)
    try:
        server = await svc.create(
            user_id,
            name=body.name,
            preset=body.preset,
            idle_timeout_minutes=body.idle_timeout_minutes,
            switches=ServerSwitches(
                body.allow_remote_install, body.allow_remote_invoke, body.allow_terminal, body.allow_log_streaming
            ),
            agent_settings=body.agent_settings.model_dump() if body.agent_settings else None,
        )
    except ManagedServerError as exc:
        _raise(exc)
    _audit(
        context,
        user_id,
        server,
        "created",
        preset=server["preset"],
        allow_remote_install=body.allow_remote_install,
        allow_remote_invoke=body.allow_remote_invoke,
        allow_terminal=body.allow_terminal,
        allow_log_streaming=body.allow_log_streaming,
        agent_settings=server.get("agent_settings"),
    )
    return {"server": server}


@router.patch("/me")
async def update_my_server(
    body: UpdateBody, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = _service(context)
    try:
        server = await svc.update(
            user_id,
            name=body.name,
            idle_timeout_minutes=body.idle_timeout_minutes,
            agent_settings=body.agent_settings.model_dump() if body.agent_settings is not None else None,
        )
    except ManagedServerError as exc:
        _raise(exc)
    _audit(context, user_id, server, "updated", **body.model_dump(exclude_none=True))
    return {"server": server}


@router.post("/me/start", status_code=202)
async def start_my_server(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = _service(context)
    try:
        server = await svc.start(user_id)
    except ManagedServerError as exc:
        _raise(exc)
    _audit(context, user_id, server, "started")
    return {"server": server}


@router.post("/me/stop", status_code=202)
async def stop_my_server(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = _service(context)
    try:
        server = await svc.stop(user_id)
    except ManagedServerError as exc:
        _raise(exc)
    _audit(context, user_id, server, "stopped")
    return {"server": server}


@router.delete("/me", status_code=202)
async def remove_my_server(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = getattr(context, "managed_servers", None)
    if svc is None:
        raise HTTPException(
            503, detail={"code": "managed_servers_disabled", "message": "Cloud servers are not available."}
        )
    server = await svc.get(user_id)  # removal works even if the feature was switched off since creation
    try:
        await svc.destroy(user_id)
    except ManagedServerError as exc:
        _raise(exc)
    _audit(context, user_id, server, "removed")
    return {"removing": True}


@router.get("/me/logs")
async def my_server_logs(
    tail: int = Query(100, ge=1, le=1000),
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    svc = _service(context)
    try:
        from pai.managed_servers.provider import ProviderError

        try:
            return {"logs": await svc.logs(user_id, tail)}
        except ProviderError as exc:
            raise HTTPException(502, detail={"code": "provider_error", "message": str(exc)}) from None
    except ManagedServerError as exc:
        _raise(exc)


@router.get("/admin/all")
async def admin_list(
    admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = getattr(context, "managed_servers", None)
    return {
        "servers": await svc.list_all() if svc else [],
        "sandbox": await svc.sandbox_runtime() if svc and svc.config.enabled else None,
        "sandbox_required": bool(svc and svc.config.require_sandbox_runtime),
    }


class HoursLimitBody(BaseModel):
    hours: float | None = Field(default=None, gt=0, le=744)


async def _owner_of(svc: ManagedServerService | None, server_id: str) -> str:
    owner = await svc.user_of(server_id) if svc else None
    if owner is None:
        raise HTTPException(404, detail={"code": "no_server", "message": "No such server."})
    return owner


@router.post("/admin/{server_id}/stop", status_code=202)
async def admin_stop(
    server_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = getattr(context, "managed_servers", None)
    owner = await _owner_of(svc, server_id)
    try:
        server = await svc.stop(owner, reason="admin")
    except ManagedServerError as exc:
        _raise(exc)
    _audit(context, admin_id, server, "stopped_by_admin", owner=owner)
    return {"server": server}


@router.put("/admin/{server_id}/hours-limit")
async def admin_hours_limit(
    server_id: str,
    body: HoursLimitBody,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    svc = getattr(context, "managed_servers", None)
    owner = await _owner_of(svc, server_id)
    try:
        server = await svc.set_hours_limit(owner, body.hours)
    except ManagedServerError as exc:
        _raise(exc)
    _audit(context, admin_id, server, "hours_limit_set_by_admin", owner=owner, hours=body.hours)
    return {"server": server}


@router.delete("/admin/{server_id}", status_code=202)
async def admin_remove(
    server_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = getattr(context, "managed_servers", None)
    owner = await _owner_of(svc, server_id)
    server = await svc.get(owner)
    try:
        await svc.destroy(owner)
    except ManagedServerError as exc:
        _raise(exc)
    _audit(context, admin_id, server, "removed_by_admin", owner=owner)
    return {"removing": True}
