"""Device routes: register, list, heartbeat, and WebSocket."""

from __future__ import annotations

import asyncio
import base64
import logging
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketState

from pai.api.client_address import client_address
from pai.api.dependencies import get_current_user, get_db, get_source_device_id, user_is_admin
from pai.api.routes.task_stream import session_owned_by_other
from pai.app_context import PAIAppContext, get_app_context
from pai.common.enums.device import DeviceMessageType
from pai.common.enums.permission import Origin
from pai.devices.manager import DeviceManager
from pai.devices.models import (
    DeviceFrame,
    DeviceRegistration,
    DeviceRegistrationResponse,
    DeviceStatus,
)
from pai.devices.resource_summary import DeviceResourcesOut, summarize_resources
from pai.devices.websocket import WebSocketDeviceConnection
from pai.documents.index import SERVER_DEVICE_ID
from pai.observability import frames as frame_trace
from pai.orchestration.capability_router import CapabilityNotAvailable
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.models import TaskSpec
from pai.security.audit.models import AuditEventType
from pai.security.consent.models import ConfirmationInfo
from pai.tasks.models import TaskStatus

if TYPE_CHECKING:
    pass

router = APIRouter(prefix="/devices", tags=["devices"])

_DEVICE_NAME_MAX_CHARS = 80
logger = logging.getLogger(__name__)


# ============================================================
# Models
# ============================================================


class DevicePlugin(BaseModel):
    id: str
    version: str
    enabled: bool
    capabilities: list[str]


class PluginSyncRequest(BaseModel):
    plugins: list[DevicePlugin]


class RegisterRequest(BaseModel):
    device: dict[str, Any]
    device_id: str | None = None  # existing id, when re-registering


# ============================================================
# Enrollment: a PAI-managed container signs in with a single-use secret, never the owner's password
# ============================================================


class EnrollRequest(BaseModel):
    enroll_token: str


class DeviceTokenResponse(BaseModel):
    access_token: str
    user_id: str
    device_id: str


class EnrollmentTokenRequest(BaseModel):
    """``device_id``: one of your devices that should sign in again; left out = a device that is new to PAI."""

    device_id: str | None = None


class EnrollmentTokenResponse(BaseModel):
    """The code itself, shown once: the server keeps only its hash."""

    enroll_token: str
    device_id: str
    expires_in_minutes: int


@router.post("/enrollment-token", response_model=EnrollmentTokenResponse)
async def create_enrollment_token(
    payload: EnrollmentTokenRequest,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> EnrollmentTokenResponse:
    """A sign-in code for a device you run yourself (``PAI_ENROLL_TOKEN``), so it never needs your password.

    One use, 15 minutes; a newer code for the same device replaces it. The only way in for ``pai-device`` when the
    account uses two-step verification (ISS-0377). Needs a login: a device credential cannot make codes."""
    from pai.devices.enrollment import mint_enrollment
    from pai.security.tokens.device_scope import ENROLLMENT_TTL

    if payload.device_id is None:
        device_id = str(uuid4())
    else:
        device_id = (await _owned_device(context, payload.device_id, user_id)).id
    secret = await mint_enrollment(session, user_id, device_id)
    await session.commit()
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.DEVICE_SIGN_IN_CODE_ISSUED,
        user_id=user_id,
        device_id=device_id,
        allowed=True,
        reason="device sign-in code created",
        metadata={"new_device": payload.device_id is None},
    )
    return EnrollmentTokenResponse(
        enroll_token=secret, device_id=device_id, expires_in_minutes=int(ENROLLMENT_TTL.total_seconds() // 60)
    )


@router.post("/enroll", response_model=DeviceTokenResponse)
async def enroll_device(payload: EnrollRequest, session: AsyncSession = Depends(get_db)) -> DeviceTokenResponse:
    """Public route (the device has no token yet). One secret, one use, 15 minutes; answers the same 401 for
    unknown, expired and spent secrets."""
    from pai.devices.enrollment import redeem_enrollment
    from pai.security.tokens.device_scope import create_device_token

    redeemed = await redeem_enrollment(session, payload.enroll_token)
    if redeemed is None:
        raise HTTPException(401, "Invalid or expired enrollment token")
    user_id, device_id = redeemed
    return DeviceTokenResponse(
        access_token=create_device_token(user_id, device_id), user_id=user_id, device_id=device_id
    )


@router.post("/token/refresh", response_model=DeviceTokenResponse)
async def refresh_device_token(
    request: Request,
    context: PAIAppContext = Depends(get_app_context),
) -> DeviceTokenResponse:
    """A device holding a still-valid device token gets a fresh one (credential rotation).

    Refused (401) once the device record is gone (deleted) or no longer belongs to the token's user, or the
    owner account is gone: that is how a deleted device's token stops being renewable (ISS-0015)."""
    from pai.security.tokens.device_scope import create_device_token

    device_id = getattr(request.state, "device_scope", None)
    if not device_id:
        raise HTTPException(403, "Only a device credential can be refreshed here")
    user_id = request.state.user_id
    device = await context.orchestrator.device_manager.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(401, "This device no longer exists; enroll it again")
    from sqlalchemy import select

    from pai.storage.models import UserModel

    async with context.database.session() as s:
        owner = (await s.execute(select(UserModel.id).where(UserModel.id == user_id))).scalar_one_or_none()
    if owner is None:
        raise HTTPException(401, "The owner of this device no longer exists")
    return DeviceTokenResponse(
        access_token=create_device_token(user_id, device_id), user_id=user_id, device_id=device_id
    )


# ============================================================
# Register
# ============================================================


@router.post("/register")
async def register_device(
    request: Request,
    payload: DeviceRegistration,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> DeviceRegistrationResponse:
    """
    Register a device.

    If payload.device_id matches an existing device, refresh its
    metadata in place. If it matches a device that exists only in
    the DB (server restarted), restore it into memory with the
    caller-supplied id. Otherwise mint a new id.
    """
    try:
        client = client_address(request)
        logger.info(
            "Device registration from %s: name=%s existing_id=%s",
            client,
            payload.device.name,
            payload.device_id,
        )

        scope = getattr(request.state, "device_scope", None)
        if scope and payload.device_id != scope:
            raise HTTPException(403, "This credential is bound to another device")
        if payload.device_id == SERVER_DEVICE_ID:
            # "server" names the user's own uploads in the document index; a real device must never share it (ISS-0074).
            raise HTTPException(400, f"The device id '{SERVER_DEVICE_ID}' is reserved")

        device_manager = context.orchestrator.device_manager

        device = await device_manager.register(registration=payload, user_id=user_id)
        return DeviceRegistrationResponse(
            success=True,
            device_id=device.id,
            device=device,
            message="Device registered",
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Device registration failed")
        raise HTTPException(
            status_code=500,
            detail="Failed to register device",
        ) from exc


# ============================================================
# List devices
# ============================================================


@router.get("/list/{user_id}", response_model=None)
async def list_devices(
    user_id: str,
    context: PAIAppContext = Depends(get_app_context),
    current_user: str = Depends(get_current_user),
) -> Any:
    if user_id != current_user:
        raise HTTPException(403, "You can only list your own devices")
    devices = await context.orchestrator.device_manager.list_devices(user_id)
    return devices


@router.post("/{device_id}/disconnect", response_model=None)
async def disconnect_my_device(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    dm = context.orchestrator.device_manager
    device = await dm.get(device_id)
    if device is None:
        raise HTTPException(404, "Device not found")
    if getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, "Device not found")
    await dm.disconnect(device_id)
    return {"device_id": device_id, "disconnected": True}


@router.delete("/{device_id}", status_code=204)
async def remove_my_device(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> Response:
    dm = context.orchestrator.device_manager
    device = await dm.get(device_id)
    if device is None:
        raise HTTPException(404, "Device not found")
    if getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, "Device not found")
    servers = getattr(context, "managed_servers", None)
    if servers is not None and await servers.server_for_device(device_id) is not None:
        # A cloud server's device cannot be removed on its own: removing it removes the server (container, files).
        await servers.destroy(user_id)
        return Response(status_code=204)
    removed = await dm.unregister(device_id)
    if not removed:
        raise HTTPException(404, "Device not found")
    return Response(status_code=204)


# ============================================================
# Remote access (what other devices may do to this one)
# ============================================================


class RemoteAccessUpdate(BaseModel):
    """Send only what changes (``None`` = leave as is)."""

    allow_remote_install: bool | None = None
    allow_remote_invoke: bool | None = None


def _remote_access_view(device: Any) -> dict[str, Any]:
    return {
        "device_id": device.id,
        "name": device.name,
        "allow_remote_install": bool(getattr(device, "allow_remote_install", False)),
        "allow_remote_invoke": bool(getattr(device, "allow_remote_invoke", False)),
    }


# ============================================================
# Live log streaming (Gate B of channels): may lines of files on THIS device leave it?
# ============================================================


class LogStreamingUpdate(BaseModel):
    allow_log_streaming: bool


async def _owned_device(context: PAIAppContext, device_id: str, user_id: str) -> Any:
    device = await context.orchestrator.device_manager.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, "Device not found")
    return device


@router.get("/{device_id}/log-streaming")
async def get_log_streaming(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    device = await _owned_device(context, device_id, user_id)
    return {"device_id": device.id, "name": device.name, "allow_log_streaming": bool(device.allow_log_streaming)}


@router.put("/{device_id}/log-streaming")
async def set_log_streaming(
    device_id: str,
    payload: LogStreamingUpdate,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Turn live log streaming on or off for ONE of your devices (off by default; owner only; audited).
    Turning it off closes that device's open channels right away."""
    dm = context.orchestrator.device_manager
    before = bool((await _owned_device(context, device_id, user_id)).allow_log_streaming)
    updated = await dm.set_log_streaming(device_id, payload.allow_log_streaming)
    if updated is None:
        raise HTTPException(404, "Device not found")
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.DEVICE_LOG_STREAMING_CHANGED,
        user_id=user_id,
        device_id=device_id,
        allowed=True,
        reason="log streaming switch changed",
        metadata={"before": before, "after": bool(updated.allow_log_streaming)},
    )
    channels = getattr(context, "channels", None)
    if channels is not None and not updated.allow_log_streaming:
        await channels.streaming_disabled(device_id)
    return {"device_id": updated.id, "name": updated.name, "allow_log_streaming": bool(updated.allow_log_streaming)}


# ============================================================
# Resource reporting: may THIS device tell PAI its CPU / memory / battery / network figures? ON by default.
# ============================================================


class ResourceReportingUpdate(BaseModel):
    allow_resource_reporting: bool


@router.get("/{device_id}/resource-reporting")
async def get_resource_reporting(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    device = await _owned_device(context, device_id, user_id)
    return {
        "device_id": device.id,
        "name": device.name,
        "allow_resource_reporting": bool(device.allow_resource_reporting),
    }


@router.get("/{device_id}/resources/latest", response_model=DeviceResourcesOut)
async def get_latest_resources(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> DeviceResourcesOut:
    """The latest CPU / memory / disk / battery / network figures of one of YOUR devices (owner only; someone else's
    device is 'not found'). Honours the device's resource-reporting switch: off = no figures, and a stale or missing
    sample is reported as such, never as zeros."""
    device = await _owned_device(context, device_id, user_id)
    sharing = bool(device.allow_resource_reporting)
    service = getattr(context, "device_resources", None)
    latest = service.latest(device_id) if service is not None and sharing else None
    return summarize_resources(device_id, sharing, latest)


@router.put("/{device_id}/resource-reporting")
async def set_resource_reporting(
    device_id: str,
    payload: ResourceReportingUpdate,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Turn resource reporting on or off for ONE of your devices (on by default; owner only; audited). Turning it off
    stops the device sending and deletes the figures PAI kept for it."""
    dm = context.orchestrator.device_manager
    before = bool((await _owned_device(context, device_id, user_id)).allow_resource_reporting)
    updated = await dm.set_resource_reporting(device_id, payload.allow_resource_reporting)
    if updated is None:
        raise HTTPException(404, "Device not found")
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.DEVICE_RESOURCE_REPORTING_CHANGED,
        user_id=user_id,
        device_id=device_id,
        allowed=True,
        reason="resource reporting switch changed",
        metadata={"before": before, "after": bool(updated.allow_resource_reporting)},
    )
    service = getattr(context, "device_resources", None)
    if service is not None and not updated.allow_resource_reporting:
        await service.forget(device_id, delete_stored=True)
    return {
        "device_id": updated.id,
        "name": updated.name,
        "allow_resource_reporting": bool(updated.allow_resource_reporting),
    }


# ============================================================
# Live terminal: may the owner open a shell on THIS device? (see pai.terminal)
# ============================================================


class TerminalAccessUpdate(BaseModel):
    allow_terminal: bool


@router.get("/{device_id}/terminal-access")
async def get_terminal_access(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    device = await _owned_device(context, device_id, user_id)
    return {"device_id": device.id, "name": device.name, "allow_terminal": bool(device.allow_terminal)}


@router.put("/{device_id}/terminal-access")
async def set_terminal_access(
    device_id: str,
    payload: TerminalAccessUpdate,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Turn the live terminal on or off for ONE of your devices (off by default; owner only; audited).
    Turning it off ends that device's open terminals right away."""
    dm = context.orchestrator.device_manager
    before = bool((await _owned_device(context, device_id, user_id)).allow_terminal)
    updated = await dm.set_terminal_access(device_id, payload.allow_terminal)
    if updated is None:
        raise HTTPException(404, "Device not found")
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.DEVICE_TERMINAL_CHANGED,
        user_id=user_id,
        device_id=device_id,
        allowed=True,
        reason="terminal switch changed",
        metadata={"before": before, "after": bool(updated.allow_terminal)},
    )
    terminal = getattr(context, "terminal", None)
    if terminal is not None and not updated.allow_terminal:
        await terminal.switch_disabled(device_id)
    return {"device_id": updated.id, "name": updated.name, "allow_terminal": bool(updated.allow_terminal)}


class DeviceRename(BaseModel):
    name: str


@router.patch("/{device_id}")
async def rename_device(
    device_id: str,
    payload: DeviceRename,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Rename one of your devices (1 to 80 characters). The name sticks: the app's automatic default name
    no longer replaces it when the app registers again."""
    name = " ".join((payload.name or "").split())
    if not 1 <= len(name) <= _DEVICE_NAME_MAX_CHARS:
        raise HTTPException(422, "The name must be 1 to 80 characters.")
    dm = context.orchestrator.device_manager
    device = await dm.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, "Device not found")
    updated = await dm.rename(device_id, name)
    if updated is None:
        raise HTTPException(404, "Device not found")
    return {"id": updated.id, "name": updated.name}


@router.get("/{device_id}/remote-access")
async def get_remote_access(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    device = await context.orchestrator.device_manager.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, "Device not found")
    return _remote_access_view(device)


@router.put("/{device_id}/remote-access")
async def set_remote_access(
    device_id: str,
    payload: RemoteAccessUpdate,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Turn remote plugin install / remote plugin use on or off for ONE of your devices.

    Both are off by default. While off, nothing outside the device (another of your devices, the
    web, a schedule, an agent) can install plugins on it or run plugins on it. Owner only;
    every change is audited.
    """
    dm = context.orchestrator.device_manager
    device = await dm.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, "Device not found")
    before = _remote_access_view(device)
    updated = await dm.set_remote_access(
        device_id, install=payload.allow_remote_install, invoke=payload.allow_remote_invoke
    )
    if updated is None:
        raise HTTPException(404, "Device not found")
    after = _remote_access_view(updated)
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.DEVICE_REMOTE_ACCESS_CHANGED,
        user_id=user_id,
        device_id=device_id,
        allowed=True,
        reason="remote access settings changed",
        metadata={
            "before": {k: before[k] for k in ("allow_remote_install", "allow_remote_invoke")},
            "after": {k: after[k] for k in ("allow_remote_install", "allow_remote_invoke")},
        },
    )
    return after


# ============================================================
# Heartbeat (HTTP)
# ============================================================


class CrashReportIn(BaseModel):
    kind: str = "crash"
    summary: str = ""
    version: str = ""
    python: str = ""
    platform: str = ""
    occurred_at: str = ""
    traceback: str = ""


async def _own_device(context: PAIAppContext, user_id: str, device_id: str) -> Any:
    device = await context.orchestrator.device_manager.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(status_code=404, detail="device not found")  # someone else's device: not found
    return device


def _crash_store(context: PAIAppContext) -> Any:
    store = getattr(context, "crash_reports", None)
    if store is None:
        raise HTTPException(503, "Crash reports are not available on this server")
    return store


@router.post("/{device_id}/known-folders", response_model=None)
async def post_known_folders(
    device_id: str,
    payload: dict[str, Any],
    request: Request,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """A device tells the server where its own folders are (Downloads, Documents, ...), so a name the user says can
    become a path on THAT device (design PAI-PLG-015). Its own credential is enough and it can only report about itself.
    Advisory: unknown names and non-absolute paths are dropped, and a report never grants access (the owner's folder
    rules and the device's own check decide that)."""
    from pai.files import KnownFoldersReport
    from pai.security.tokens.device_scope import enforce_device_scope
    from pai.storage.repositories.device import DeviceRepository

    enforce_device_scope(request, device_id)
    await _own_device(context, user_id, device_id)
    report = KnownFoldersReport.model_validate(payload)
    stored = report.model_dump(mode="json")
    await DeviceRepository(db).set_known_folders(device_id, stored)
    await db.commit()
    return {"ok": True, "device_id": device_id, "folders": sorted(stored["folders"]), "volumes": len(stored["volumes"])}


@router.get("/{device_id}/known-folders", response_model=None)
async def get_known_folders(
    device_id: str,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """The owner's view of what the device reported (someone else's device = not found). A device credential cannot
    call this (it is not on its allowed list)."""
    from pai.storage.repositories.device import DeviceRepository

    await _own_device(context, user_id, device_id)
    record = await DeviceRepository(db).get(device_id)
    reported = getattr(record, "known_folders", None) or {"folders": {}, "volumes": []}
    return {
        "device_id": device_id,
        "reported_at": getattr(record, "known_folders_reported_at", None),
        **reported,
    }


@router.post("/{device_id}/crash-report", status_code=201, response_model=None)
async def post_crash_report(
    device_id: str,
    payload: CrashReportIn,
    request: Request,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> Any:
    """A device uploads the redacted traceback of its last crash. Its own credential is enough; it can only
    report about itself (`enforce_device_scope`), and the server redacts and bounds the text again."""
    from pai.security.tokens.device_scope import enforce_device_scope

    enforce_device_scope(request, device_id)
    await _own_device(context, user_id, device_id)
    return _crash_store(context).add(user_id, device_id, payload.model_dump())


@router.get("/{device_id}/crash-reports", response_model=None)
async def list_crash_reports(
    device_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """The owner's view: newest first. A device credential cannot call this (it is not on its allowed list)."""
    await _own_device(context, user_id, device_id)
    return {"device_id": device_id, "reports": _crash_store(context).list(user_id, device_id)}


@router.delete("/{device_id}/crash-reports", response_model=None)
async def clear_crash_reports(
    device_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    await _own_device(context, user_id, device_id)
    return {"removed": _crash_store(context).clear(user_id, device_id)}


async def _ingest_resources(context: PAIAppContext, device: Any, payload: Any) -> None:
    """Hand the figures that came with a heartbeat to the resource service, if the owner shares them (the switch is
    checked HERE, on the server, whatever the device believes). Never raises: bad figures must not break liveness."""
    service = getattr(context, "device_resources", None)
    if service is None or device is None or not isinstance(payload, dict):
        return
    if payload.get("resources") is None and payload.get("profile") is None:
        return
    if not getattr(device, "allow_resource_reporting", True):
        return
    try:
        await service.ingest(device.id, payload.get("resources"), payload.get("profile"))
    except Exception as exc:  # noqa: BLE001 - a bad resource sample is dropped and logged
        logger.debug("resource sample of %s dropped: %s", device.id, exc)


@router.post("/{device_id}/heartbeat", response_model=None)
async def device_heartbeat(
    device_id: str,
    payload: dict[str, Any],
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    logger.debug("Heartbeat from device %s", device_id)
    dm = context.orchestrator.device_manager
    device = await dm.get(device_id)
    # Someone else's device is "not found" (also stops a user keeping another user's device online).
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(status_code=404, detail="device not found")
    await dm.registry.heartbeat(device_id)  # refreshes last_seen: presence is judged on it
    await dm.update_status(device_id, status=DeviceStatus.ONLINE)
    await _ingest_resources(context, device, payload)
    return {"status": "ok"}


class InvokeRequest(BaseModel):
    capability: str
    parameters: dict[str, Any] = {}
    timeout_seconds: float = 60.0
    session_id: str | None = None  # default "tester:<user_id>"
    wait_seconds: float = 15.0  # how long to wait for the result


class InvokeResponse(BaseModel):
    """Result of the plugin tester's run. It is a REAL task (visible in Tasks, audited)."""

    task_id: str
    status: str
    ok: bool = False
    device_id: str
    capability: str
    result: Any | None = None
    error: str | None = None
    awaiting_confirmation: bool = False
    confirmation: ConfirmationInfo | None = None


def _jsonable(value: Any) -> Any:
    """Make an executor result JSON-safe (it may hold pydantic models / frames / bytes)."""
    from fastapi.encoders import jsonable_encoder

    try:
        return jsonable_encoder(value, custom_encoder={bytes: lambda b: base64.b64encode(b).decode()})
    except Exception:  # noqa: BLE001 — never 500 on an odd result shape
        return str(value)


def _invoke_response(task: Any, device_id: str, capability: str) -> InvokeResponse:
    awaiting = task.status == TaskStatus.PAUSED and task.confirmation is not None
    res = task.result
    out = None
    if res is not None:
        out = _jsonable(res.output if res.output is not None else res.model_dump(mode="json"))
    return InvokeResponse(
        task_id=task.id,
        status=task.status.value,
        device_id=device_id,
        capability=capability,
        ok=task.status == TaskStatus.COMPLETED and (res is None or bool(res.success)),
        result=out,
        error=task.error or (res.error if res is not None else None),
        awaiting_confirmation=awaiting,
        confirmation=task.confirmation if awaiting else None,
    )


@router.post("/{device_id}/invoke", response_model=InvokeResponse)
async def invoke_on_device(
    device_id: str,
    payload: InvokeRequest,
    response: Response,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    source_device_id: str | None = Depends(get_source_device_id),
) -> InvokeResponse:
    """Run a capability on a device THROUGH THE REAL PIPELINE (the plugin tester).

    Same path as every other task: resolve -> authorize (policies, risk, audit) -> task record
    -> confirmation gate -> execute. The only special case: an ADMIN (decided here from the DB)
    skips the confirmation prompt of LOW/MEDIUM risk actions; policy DENY still blocks them, and a
    HIGH/CRITICAL or parameter-bound action (shell.exec, process.kill, docker.stop, files.write ...)
    asks them like anyone else (ISS-0438: a stolen admin token must not run host commands unasked).
    Whoever's action needs confirmation gets HTTP 202 with ``awaiting_confirmation`` and the
    ``confirmation`` details; they approve via ``POST /tasks/{task_id}/confirm`` and poll/stream the task.
    """
    dm = context.orchestrator.device_manager
    device = await dm.get(device_id)
    if device is None:
        raise HTTPException(404, f"Device '{device_id}' not found")
    if getattr(device, "user_id", None) and device.user_id != user_id:
        raise HTTPException(404, f"Device '{device_id}' not found")
    if not await dm.is_connected(device_id):
        raise HTTPException(409, f"Device '{device_id}' is not connected")
    if payload.session_id and await session_owned_by_other(context, payload.session_id, user_id):
        raise HTTPException(403, "Session belongs to another user")  # ISS-0435

    is_admin = await user_is_admin(session, user_id)
    exec_ctx = ExecutionContext(
        user_id=user_id,
        session_id=payload.session_id or f"tester:{user_id}",
        origin=Origin.USER_DIRECT,
        pre_approved=is_admin,  # set by the server only; never from the request
        # ... and only an admin's convenience: a HIGH/CRITICAL or parameter-bound action still asks (ISS-0438).
        admin_pre_approval=is_admin,
        device_id=device_id,
        source_device_id=source_device_id,  # the target's "allow remote use" switch applies unless == device_id
        # Trusted scope: the device was just checked to be this user's own and online.
        metadata={"allowed_devices": [device_id]},
    )
    spec = TaskSpec(
        id=f"tester_{uuid4().hex[:12]}",
        name=payload.capability,
        capability=payload.capability,
        parameters=dict(payload.parameters),
        preferred_device=device_id,
        timeout=payload.timeout_seconds,
        retry_count=0,
        metadata={"source": "plugin_tester"},
    )
    tm = context.orchestrator.task_manager
    try:
        await tm.run(spec, exec_ctx, wait=False)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except CapabilityNotAvailable as exc:
        raise HTTPException(409, detail={"code": "capability_unavailable", "message": str(exc.error.reason)}) from exc
    task = await tm.find_by_idempotency_key(
        f"{exec_ctx.request_id}:{spec.id}", user_id=user_id, session_id=exec_ctx.session_id
    )
    if task is None:
        raise HTTPException(500, "Task was not created")

    # Wait for the result — but not for a human: a pending confirmation returns at once.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, min(payload.wait_seconds, payload.timeout_seconds, 120.0))
    while True:
        task = await tm.get(task.id)
        if task.terminal or (task.status == TaskStatus.PAUSED and task.confirmation is not None):
            break
        if loop.time() >= deadline:
            break
        await asyncio.sleep(0.1)

    out = _invoke_response(task, device_id, payload.capability)
    if out.awaiting_confirmation:
        response.status_code = 202
    return out


@router.post("/{device_id}/trust")
async def trust_device(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    dm = context.orchestrator.device_manager
    device = await dm.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, "Device not found")
    await context.orchestrator.plugin_guard.trust_device(user_id, device_id)
    return {"device_id": device_id, "trusted": True}


@router.delete("/{device_id}/trust", status_code=204)
async def untrust_device(
    device_id: str,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str = Depends(get_current_user),
) -> Response:
    await context.orchestrator.plugin_guard.untrust_device(user_id, device_id)
    return Response(status_code=204)


# ============================================================
# Device WebSocket
# ============================================================


async def dispatch_device_frame(
    frame: DeviceFrame,
    *,
    device_id: str,
    context: PAIAppContext,
    websocket: WebSocket,
) -> None:
    """Handle one frame received from a device (device → backend)."""
    device_manager = context.orchestrator.device_manager
    ftype = frame.type
    logger.debug("Device frame [%s]: %s", device_id, ftype)
    frame_trace.record("in", device_id, frame)

    if ftype == DeviceMessageType.PING.value:
        await websocket.send_json({"type": "pong", "device_id": device_id})

    elif ftype == DeviceMessageType.HEARTBEAT.value:
        await device_manager.registry.heartbeat(device_id)
        await device_manager.mark_seen(device_id)
        extra = frame.model_extra or {}
        tasks = extra.get("tasks")
        if isinstance(tasks, dict):  # the device's lease: what it is running right now
            device_executor = context.orchestrator.executor_manager.get("device_executor")
            running, unsent = tasks.get("running"), tasks.get("unsent")
            if device_executor is not None and isinstance(running, list) and isinstance(unsent, list):
                device_executor.reconcile_device(
                    device_id,
                    [str(r) for r in running],
                    [str(r) for r in unsent],
                    min_age=device_executor.lease_min_age_seconds,
                )
        if "resources" in extra or "profile" in extra:
            await _ingest_resources(context, await device_manager.get(device_id), extra)
        await websocket.send_json({"type": "heartbeat_ack", "device_id": device_id})

    elif ftype == DeviceMessageType.RESULT.value:
        logger.info("Result from %s: request_id=%s", device_id, frame.request_id)
        device_executor = context.orchestrator.executor_manager.get("device_executor")
        if device_executor is not None and frame.request_id:
            if device_executor.late_result_handler is None:  # the executor is registered after the app context is built
                device_executor.late_result_handler = context.orchestrator.task_manager.accept_late_result
            device_executor.deliver_result(frame.request_id, frame, device_id=device_id)
        if frame.request_id:
            # Tell the device it can forget this result, whether it was taken, was a repeat or came too late.
            await websocket.send_json({"type": "result_ack", "request_id": frame.request_id})

    elif ftype == DeviceMessageType.DEVICE_TASKS.value:
        # What the device is running / still holds after (re)connecting: stop waiting for what it no longer has.
        extra = frame.model_extra or {}
        device_executor = context.orchestrator.executor_manager.get("device_executor")
        if device_executor is not None:
            running, unsent = extra.get("running"), extra.get("unsent")
            if isinstance(running, list) and isinstance(unsent, list):  # a malformed report changes nothing
                device_executor.reconcile_device(device_id, [str(r) for r in running], [str(r) for r in unsent])

    elif ftype == DeviceMessageType.CONTROL_ACK.value:
        device_executor = context.orchestrator.executor_manager.get("device_executor")
        if device_executor is None or not device_executor.handle_control_ack(frame):
            logger.debug("Unmatched control_ack from %s: %s", device_id, frame.request_id)

    elif ftype in (
        DeviceMessageType.STREAM_START.value,
        DeviceMessageType.STREAM_FRAME.value,
        DeviceMessageType.STREAM_END.value,
    ):
        await context.orchestrator.task_manager.on_stream_frame(frame)
        if ftype == DeviceMessageType.STREAM_END.value:
            # End of stream completes the (otherwise open-ended) task.
            device_executor = context.orchestrator.executor_manager.get("device_executor")
            if device_executor is not None and frame.request_id:
                device_executor.deliver_result(frame.request_id, frame)

    elif ftype == DeviceMessageType.PLUGIN_PROGRESS.value:
        # A device reports how far a plugin install/uninstall got. Only its own operations count
        # (PluginOperations checks the operation belongs to THIS device).
        extra = frame.model_extra or {}
        op_id = extra.get("operation_id")
        ops = context.orchestrator.plugin_manager.operations
        if op_id and ops is not None:
            await ops.progress(
                str(op_id),
                device_id=device_id,
                status=str(frame.status or ""),
                error=frame.error,
                error_code=extra.get("error_code"),
                version=extra.get("version"),
            )
        else:
            logger.debug("plugin.progress without an operation id from %s", device_id)

    elif ftype in ("channel.data", "channel.event"):
        # Lines of a live channel. Hot path: not logged; the service ignores anything not for one of THIS device's channels.
        if getattr(context, "channels", None) is not None:
            await context.channels.on_device_frame(device_id, frame.model_dump(exclude_none=True))

    elif ftype in ("terminal.output", "terminal.ready", "terminal.exit"):
        # Hot path and private: never logged. The service only accepts frames for THIS device's own sessions.
        if getattr(context, "terminal", None) is not None:
            await context.terminal.on_device_frame(device_id, frame.model_dump(exclude_none=True))

    elif ftype == DeviceMessageType.EVENT.value:
        extra = frame.model_extra or {}
        if extra.get("event") == "agent_ready" and getattr(context, "channels", None) is not None:
            context.channels.note_device_kinds(device_id, extra.get("channels"))
            logger.info("Event from %s: agent_ready", device_id)
        elif extra.get("event") == "watch.report" and getattr(context, "watches", None) is not None:
            await context.watches.on_report(device_id, extra)  # a watched job's latest state (not logged: frequent)
        else:
            logger.info("Event from %s: %s", device_id, frame.model_dump_json())

    else:
        logger.warning("Unknown device message type [%s]: %s", device_id, ftype)


@router.websocket("/{device_id}/ws")
async def device_websocket(websocket: WebSocket, device_id: str) -> None:
    """
    Persistent WebSocket for a device.

    Endpoint: /api/v1/devices/{device_id}/ws  (``Authorization: Bearer`` header, single-use ``?ticket=``, or the
    deprecated ``?token=<jwt>``: ISS-0442)

    Behaviour on connect:
      1. JWT in query string is decoded → user_id. Missing/invalid → close 4401.
      2. If the device is known and owned by another user → close 4003.
      3. If the device is missing (fresh restart, DB wipe) the socket gets an
         ``error`` frame (``device_register_failed``) and closes with 4500:
         the client must register again (``POST /devices/register``).
    """
    # ---------- 1. Authenticate ----------
    # An ``Authorization: Bearer`` header (login or device credential), a single-use ``?ticket=`` (login only), or the
    # deprecated ``?token=`` while ``allow_token_in_url`` is on (agents and apps installed before ISS-0442).
    from pai.security.tokens.stream_ticket import bearer_token, redeem_stream_ticket, token_in_url_allowed

    ws_context = websocket.app.state.context
    token = bearer_token(websocket.headers)
    ticket = None if token else websocket.query_params.get("ticket")
    if not token and not ticket and token_in_url_allowed(ws_context):
        token = websocket.query_params.get("token")
    user_id: str | None = None

    if not token and not ticket:
        logger.warning("Device WS: no token for device %s", device_id)
        # Accept first so the client receives a close code instead of a
        # bare 403 upgrade rejection. Without this, dart:io surfaces a
        # generic WebSocketException and the client retries forever.
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "code": "missing_token",
                "message": "Authentication token required",
            }
        )
        await websocket.close(code=4401)
        return

    try:
        from pai.security.tokens.auth import decode_access_token
        from pai.security.tokens.device_scope import decode_device_token, device_token_issued_at

        if ticket:
            # A ticket is a login's: the owner's app; revocation was checked when it was redeemed.
            user_id = await redeem_stream_ticket(ws_context, ticket)
            token = ""
        else:
            token = token or ""
            user_id = decode_access_token(token)
            if user_id is not None:
                from pai.security.tokens.login_revocation import login_token_is_current

                if not await login_token_is_current(websocket.app.state.context, user_id, token):
                    logger.warning(
                        "Device WS: login token for device %s refused: password changed or account gone", device_id
                    )
                    user_id = None
            elif user_id is None:
                scoped = decode_device_token(token)  # a managed container: valid for its own device only
                if scoped and scoped[1] == device_id:
                    user_id = scoped[0]
                    dm = websocket.app.state.context.orchestrator.device_manager
                    if not await dm.token_is_current(scoped[0], device_id, device_token_issued_at(token)):
                        logger.warning("Device WS: token for deleted or revoked device %s refused", device_id)
                        user_id = None
    except Exception as exc:  # noqa: BLE001 - token decode failure is logged; the socket is refused
        # Log the actual reason + a safe token fingerprint so the next
        # 403 is diagnosable from the server log alone.
        logger.warning(
            "WS token decode failed for device %s: %s (token_len=%d)",
            device_id,
            exc,
            len(token or ""),
        )
        user_id = None

    if user_id is None:
        logger.warning(
            "Device WS: invalid/expired token for device %s (token_len=%d)",
            device_id,
            len(token or ""),
        )
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "code": "invalid_token",
                "message": "Invalid or expired token",
            }
        )
        await websocket.close(code=4401)
        return

    logger.info(
        "Device WS auth OK: device=%s user=%s",
        device_id,
        user_id,
    )

    context = websocket.app.state.context
    device_manager: DeviceManager = context.orchestrator.device_manager

    logger.info(
        "Device WS connect: device=%s user=%s",
        device_id,
        user_id,
    )

    # ---------- 2. Look up the device ----------
    device = await device_manager.get(device_id)

    # ---------- 3. A device that is not registered is refused (the client registers again) ----------
    if device is None:
        logger.error(
            "Device %s not in registry — refusing the socket for user %s",
            device_id,
            user_id,
        )
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "code": "device_register_failed",
                "message": "Device not found",
            }
        )
        await websocket.close(code=4500)
        return

    # ---------- 4. Ownership check ----------
    if device.user_id is not None and device.user_id != user_id:
        logger.warning(
            "Device WS ownership mismatch: device=%s owner=%s caller=%s",
            device_id,
            device.user_id,
            user_id,
        )
        await websocket.accept()
        await websocket.send_json(
            {
                "type": "error",
                "code": "device_not_owned",
                "message": "Device belongs to a different user",
            }
        )
        await websocket.close(code=4003)
        return

    # ---------- 5. Accept and attach ----------
    await websocket.accept()
    logger.info("Device verified: %s (%s)", device_id, device.name)

    connection = WebSocketDeviceConnection(
        device_id=device_id,
        websocket=websocket,
    )

    try:
        await connection.connect()
        await device_manager.attach_connection(device_id, connection)
        logger.info("Device connection attached: %s", device_id)

        me = await device_manager.get(device_id)
        _device_executor = context.orchestrator.executor_manager.get("device_executor")
        if _device_executor is not None:
            _device_executor.note_connected(device_id)  # requests sent from now on follow this frame
        await websocket.send_json(
            {
                "type": "connected",
                "device_id": device_id,
                # What the owner allows others to do to this device (the device enforces it too).
                "remote_access": {
                    "install": bool(getattr(me, "allow_remote_install", False)),
                    "invoke": bool(getattr(me, "allow_remote_invoke", False)),
                },
                # Owner switches the device enforces itself (it fails closed until told).
                "device_switches": device_manager.device_switches(me),
            }
        )
        # Hand the device the watches it should be running (it replaces whatever it had).
        if getattr(context, "watches", None) is not None:
            await context.watches.sync_device(device_id)
        if getattr(context, "channels", None) is not None:
            await context.channels.device_connected(device_id)  # a channel waiting for this device re-opens

        HEARTBEAT_TIMEOUT_SECONDS = 90.0  # 3× client heartbeat interval

        while True:
            try:
                message = await asyncio.wait_for(
                    websocket.receive_json(),
                    timeout=HEARTBEAT_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                logger.warning(
                    "Device %s: no frame in %.0fs — closing stale socket",
                    device_id,
                    HEARTBEAT_TIMEOUT_SECONDS,
                )
                break  # ← exits the OUTER loop → finally runs
            except WebSocketDisconnect:
                raise
            except Exception as exc:  # noqa: BLE001 - bad frame is logged and skipped
                logger.warning("Bad frame from %s: %s", device_id, exc)
                continue

            try:
                frame = DeviceFrame.model_validate(message)
            except Exception as exc:  # noqa: BLE001 - bad frame is logged and skipped
                logger.warning("Malformed frame from %s: %s", device_id, exc)
                continue
            await dispatch_device_frame(
                frame,
                device_id=device_id,
                context=context,
                websocket=websocket,
            )

    except WebSocketDisconnect:
        logger.info("Device WebSocket disconnected: %s", device_id)

    except RuntimeError as exc:
        # Starlette: 'Cannot call "send" once a close message has been sent.' A newer
        # socket for the same device replaced this one (attach_connection closes the old
        # connection) while we were still sending the setup frames: a reconnect race, not a fault.
        if "close message" in str(exc) or websocket.client_state != WebSocketState.CONNECTED:
            logger.info("Device %s: socket closed during setup (replaced by a newer connection)", device_id)
        else:
            logger.exception("WebSocket error for device %s", device_id)

    except Exception:
        logger.exception("WebSocket error for device %s", device_id)

    finally:
        try:
            await device_manager.detach_connection(device_id, connection)
        except Exception:
            logger.exception("Failed to detach device connection: %s", device_id)
        if getattr(context, "channels", None) is not None:
            try:
                if not await device_manager.is_connected(
                    device_id
                ):  # not when a newer socket already replaced this one
                    await context.channels.device_disconnected(device_id)
            except Exception:
                logger.exception("Failed to tell channels the device left: %s", device_id)

        if getattr(context, "terminal", None) is not None:
            try:
                if not await device_manager.is_connected(device_id):
                    await context.terminal.device_disconnected(device_id)
            except Exception:
                logger.exception("Failed to tell terminal the device left: %s", device_id)

        logger.info("Device WebSocket cleanup complete: %s", device_id)
