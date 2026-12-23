"""Live channels API (see ``pai.channels`` and design_docs/04_communication/channels_design.md).

    POST   /channels                 start one (the app's explicit action: this is Gate A)
    GET    /channels, /channels/{id}, DELETE /channels/{id}
    POST   /channels/{id}/ticket     a single-use 60 s ticket for the stream (the login token never goes in a URL)
    WS     /channels/{id}/stream     ?ticket=&from_seq=   hello, replay, then live frames
    GET    /devices/{id}/channels    what is being read on one of your devices (so you can always see and stop it)

Nothing here is reachable from chat, a schedule or an agent: there is no capability, and ``channel.`` is denied to agents.
"""

from __future__ import annotations

import asyncio
import contextlib
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, WebSocket
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from pai.api.dependencies import get_current_user, get_source_device_id
from pai.app_context import PAIAppContext, get_app_context
from pai.channels.models import Closed
from pai.channels.service import ChannelError, ChannelService

router = APIRouter(prefix="/channels", tags=["channels"])
device_router = APIRouter(prefix="/devices", tags=["channels"])


def _svc(context: PAIAppContext) -> ChannelService:
    if getattr(context, "channels", None) is None:
        raise HTTPException(503, "live logs are not available on this server")
    return context.channels


def _err(exc: ChannelError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


class CreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: str = Field(min_length=1, max_length=128)
    kind: str = Field(default="log.tail", min_length=1, max_length=64)
    version: int | None = Field(default=None, ge=1)
    params: dict[str, Any] = Field(default_factory=dict)
    # The kinds ("log.tail/1") this client can show. Absent = no restriction.
    sink_supports: list[str] | None = Field(default=None, max_length=20)


@router.post("", status_code=201)
async def create_channel(
    body: CreateBody,
    user_id: str = Depends(get_current_user),
    source_device_id: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    try:
        return await _svc(context).create(
            user_id,
            device_id=body.device_id,
            kind=body.kind,
            params=body.params,
            version=body.version,
            sink_supports=body.sink_supports,
            source_device_id=source_device_id,
        )
    except ChannelError as exc:
        raise _err(exc) from None


@router.get("")
async def list_channels(
    active_only: bool = False,
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    return {"channels": _svc(context).list(user_id, active_only=active_only)}


@router.get("/{channel_id}")
async def get_channel(
    channel_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return _svc(context).get(user_id, channel_id)
    except ChannelError as exc:
        raise _err(exc) from None


@router.delete("/{channel_id}")
async def close_channel(
    channel_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return await _svc(context).delete(user_id, channel_id)
    except ChannelError as exc:
        raise _err(exc) from None


@router.post("/{channel_id}/ticket")
async def channel_ticket(
    channel_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return _svc(context).ticket(user_id, channel_id)
    except ChannelError as exc:
        raise _err(exc) from None


@device_router.get("/{device_id}/channels")
async def device_channels(
    device_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    device = await context.orchestrator.device_manager.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, "Device not found")
    return {"channels": _svc(context).list(user_id, device_id=device_id, active_only=True)}


@router.websocket("/{channel_id}/stream")
async def channel_stream(websocket: WebSocket, channel_id: str) -> None:
    """Subscriber stream. Authenticates with a one-time ticket only; ownership is re-checked here."""
    await websocket.accept()
    context: PAIAppContext = websocket.app.state.context
    svc = getattr(context, "channels", None)
    ticket = websocket.query_params.get("ticket", "")
    try:
        from_seq = max(0, int(websocket.query_params.get("from_seq", "0")))
    except ValueError:
        from_seq = -1
    user_id = svc.redeem(ticket, channel_id) if svc is not None and from_seq >= 0 else None
    if user_id is None:
        await websocket.close(code=4401)  # no reason text: nothing to learn about the channel
        return
    try:
        sub = await svc.attach(user_id, channel_id, from_seq=from_seq)
    except ChannelError as exc:
        await websocket.close(code=4404 if exc.status == HTTPStatus.NOT_FOUND else 4409, reason=str(exc)[:100])
        return

    async def writer() -> None:
        while True:
            frame = await sub.next()
            await websocket.send_json(frame.model_dump(mode="json"))
            if isinstance(frame, Closed):
                return

    async def watcher() -> None:  # notice the client leaving; its frames are ignored
        while True:
            await websocket.receive_text()

    tasks = [asyncio.create_task(writer()), asyncio.create_task(watcher())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except Exception:  # noqa: BLE001 - stream teardown follows; the error is logged
        logger.debug("channel stream ended with an error")
    finally:
        # Started first and shielded, as in the terminal stream: this handler may itself be cancelled (the viewer
        # vanished), and a viewer that stays registered would keep the device sending its log.
        cleanup = asyncio.ensure_future(svc.detach(channel_id, sub))
        for t in tasks:
            t.cancel()
        with contextlib.suppress(BaseException):  # gather would raise a task's cancellation as if it were ours
            await asyncio.shield(cleanup)
            await asyncio.gather(*tasks, return_exceptions=True)
            await websocket.close()
