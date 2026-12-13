"""Live terminal API (see ``pai.terminal``).

    POST   /terminal/sessions            {device_id, password}  -> {session_id, ticket}
    GET    /terminal/sessions            your open terminals
    POST   /terminal/sessions/{id}/ticket  a fresh single-use ticket (reconnect before the viewer ever attached)
    DELETE /terminal/sessions/{id}
    WS     /terminal/{id}/stream         ?ticket=&cols=&rows=

Owner only, and only with the device's ``allow_terminal`` switch on and the account password re-entered for each
session. Not a capability: nothing here is reachable from chat, a schedule or an agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_user, get_db
from pai.app_context import PAIAppContext, get_app_context
from pai.security.audit.models import AuditEventType
from pai.security.tokens.auth import averify_password
from pai.storage.models import UserModel
from pai.terminal.service import TerminalError, TerminalService

router = APIRouter(prefix="/terminal", tags=["terminal"])

_DETACH_TASKS: set[asyncio.Future[None]] = set()  # keeps fire-and-forget detaches alive until they finish


def _svc(context: PAIAppContext) -> TerminalService:
    svc = getattr(context, "terminal", None)
    if svc is None:
        raise HTTPException(503, "the terminal is not available on this server")
    return svc


class OpenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


def _denied(context: PAIAppContext, user_id: str, device_id: str, reason: str) -> None:
    context.orchestrator.security_manager.audit_logger.record(
        AuditEventType.TERMINAL_DENIED, user_id=user_id, device_id=device_id, allowed=False, reason=reason
    )


@router.post("/sessions", status_code=201)
async def open_session(
    body: OpenBody,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    svc = _svc(context)
    dm = context.orchestrator.device_manager
    device = await dm.get(body.device_id)
    if device is None or getattr(device, "user_id", None) != user_id:  # someone else's or unknown: the same answer
        raise HTTPException(404, "Device not found")
    if not getattr(device, "allow_terminal", False):
        _denied(context, user_id, body.device_id, "terminal switch is off")
        raise HTTPException(403, "The terminal is turned off for this device: turn it on in this device's settings.")
    if svc.password_locked(user_id):
        _denied(context, user_id, body.device_id, "too many wrong passwords")
        raise HTTPException(429, "Too many wrong passwords. Try again in a few minutes.")
    user = (await session.execute(select(UserModel).where(UserModel.id == user_id))).scalar_one_or_none()
    if user is None or not await averify_password(body.password, user.hashed_password):
        svc.password_failed(user_id)
        _denied(context, user_id, body.device_id, "wrong password")
        raise HTTPException(403, "Wrong password.")
    svc.password_ok(user_id)
    if not await dm.is_connected(body.device_id):
        raise HTTPException(409, "The device is offline.")
    try:
        return svc.create(user_id, body.device_id)
    except TerminalError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.get("/sessions")
async def list_sessions(
    device_id: str | None = None,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    return {"sessions": _svc(context).list(user_id, device_id)}


@router.post("/sessions/{session_id}/ticket")
async def session_ticket(
    session_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return _svc(context).new_ticket(user_id, session_id)
    except TerminalError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.delete("/sessions/{session_id}")
async def close_session(
    session_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = _svc(context)
    try:
        svc._owned(user_id, session_id)
    except TerminalError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    await svc.end(session_id, "closed by the owner")
    return {"closed": True}


@router.websocket("/{session_id}/stream")
async def terminal_stream(websocket: WebSocket, session_id: str, cols: int = Query(80), rows: int = Query(24)) -> None:
    await websocket.accept()
    context: PAIAppContext = websocket.app.state.context
    svc = getattr(context, "terminal", None)
    user_id = svc.redeem(websocket.query_params.get("ticket", ""), session_id) if svc is not None else None
    if user_id is None:
        await websocket.close(code=4401)  # nothing to learn about the session
        return
    try:
        sess = await svc.attach(user_id, session_id, cols, rows)
    except TerminalError as exc:
        await websocket.close(code=4404 if exc.status == HTTPStatus.NOT_FOUND else 4409, reason=str(exc)[:100])
        return
    except BaseException:
        # The viewer vanished while the device was being told to open: never leave a shell nobody watches.
        detach = asyncio.ensure_future(svc.detach(session_id))
        _DETACH_TASKS.add(detach)
        detach.add_done_callback(_DETACH_TASKS.discard)
        raise

    async def writer() -> None:
        while True:
            frame = await svc.next_frame(sess)
            await websocket.send_json(frame)
            if frame.get("type") == "exit":
                return

    async def reader() -> None:
        while True:
            text = await websocket.receive_text()
            try:
                frame = json.loads(text)
            except ValueError:
                continue
            if isinstance(frame, dict):
                if frame.get("type") == "ping":
                    await websocket.send_json({"type": "pong"})
                else:
                    await svc.viewer_frame(session_id, frame)

    tasks = [asyncio.create_task(writer()), asyncio.create_task(reader())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except Exception:  # noqa: BLE001 - stream error is logged; cleanup follows
        logger.debug("terminal stream ended with an error")
    finally:
        # Started FIRST and shielded: if this handler is being cancelled (the viewer vanished), the cleanup task is
        # already running and the shell is still told to stop, whatever else gets interrupted below.
        cleanup = asyncio.ensure_future(svc.detach(session_id))
        for t in tasks:
            t.cancel()
        with contextlib.suppress(BaseException):  # cleanup is best effort, including when cancelled
            await asyncio.shield(cleanup)
            await asyncio.gather(*tasks, return_exceptions=True)
            await websocket.close()
