"""File transfers between the user's devices (see ``pai.transfer``).

User-facing:  POST /transfers (the app's "Send a file": the user picked the file and the device, which is the approval),
              GET /transfers, GET /transfers/{id}, POST /transfers/{id}/cancel,
              POST /transfers/{id}/pause, POST /transfers/{id}/resume (keep what arrived, continue from there)
Device-facing (the device agents call these with the user's token and X-PAI-Device-Id; each is checked against the
transfer's source / destination device, so the wrong device cannot read or write someone else's blob):
    POST /transfers/{id}/begin     size + sha256 + filename (the source device, after its own folder rules)
    PUT  /transfers/{id}/chunk     ?offset=N, raw bytes; GET /transfers/{id} says where to resume
    POST /transfers/{id}/finish    server verifies size + sha256, tells the destination
    GET  /transfers/{id}/download  Range-capable stream (the destination device)
    POST /transfers/{id}/complete  {saved_as}   |   POST /transfers/{id}/fail  {reason}
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from pai.api.dependencies import get_current_user, get_source_device_id
from pai.app_context import PAIAppContext, get_app_context
from pai.transfer.service import MAX_CHUNK, TransferError, TransferService

router = APIRouter(prefix="/transfers", tags=["transfers"])
_RANGE = re.compile(r"^bytes=(\d+)-(\d*)$")


def _svc(context: PAIAppContext) -> TransferService:
    if getattr(context, "transfers", None) is None:
        raise HTTPException(503, "file transfer is not available on this server")
    return context.transfers


def _err(exc: TransferError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


class CreateBody(BaseModel):
    to_device: str = Field(min_length=1, max_length=100)
    path: str = Field(min_length=1, max_length=1000)
    from_device: str | None = Field(default=None, max_length=100)  # default: the device making this request
    dest_path: str | None = Field(default=None, max_length=1000)


class BeginBody(BaseModel):
    size: int = Field(ge=0)
    sha256: str = Field(min_length=64, max_length=64)
    filename: str = Field(min_length=1, max_length=300)


class CompleteBody(BaseModel):
    saved_as: str | None = Field(default=None, max_length=500)


class FailBody(BaseModel):
    reason: str = Field(default="", max_length=300)


@router.post("")
async def create_transfer(
    body: CreateBody,
    user_id: str = Depends(get_current_user),
    device: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Manual send: the user chose the file and the destination in the app, so no extra approval is asked.
    Everything else still applies: both devices must be the user's and online, the remote-use switches, and the
    source device's own folder rules (it refuses a file it may not read)."""
    from_device = body.from_device or device
    if not from_device:
        raise HTTPException(400, "from_device is required (or send X-PAI-Device-Id)")
    try:
        return await _svc(context).create(
            user_id,
            from_device=from_device,
            to_device=body.to_device,
            path=body.path,
            dest_path=body.dest_path,
            source_device_id=device,
        )
    except TransferError as exc:
        raise _err(exc) from None


@router.get("")
async def list_transfers(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    return {"transfers": _svc(context).list(user_id)}


@router.get("/{tid}")
async def get_transfer(
    tid: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return _svc(context).get(user_id, tid)
    except TransferError as exc:
        raise _err(exc) from None


@router.post("/{tid}/cancel")
async def cancel_transfer(
    tid: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return await _svc(context).cancel(user_id, tid)
    except TransferError as exc:
        raise _err(exc) from None


@router.post("/{tid}/pause")
async def pause_transfer(
    tid: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """Stop moving bytes; what arrived is kept so Resume continues from there (owner only)."""
    try:
        return await _svc(context).pause(user_id, tid)
    except TransferError as exc:
        raise _err(exc) from None


@router.post("/{tid}/resume")
async def resume_transfer(
    tid: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """Continue a paused transfer from the bytes already held; the device of the current leg must be online."""
    try:
        return await _svc(context).resume(user_id, tid)
    except TransferError as exc:
        raise _err(exc) from None


@router.post("/{tid}/begin", response_model=None)
async def begin(
    tid: str,
    body: BeginBody,
    user_id: str = Depends(get_current_user),
    device: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> Any:
    try:
        return await _svc(context).begin(
            user_id, device, tid, size=body.size, sha256=body.sha256, filename=body.filename
        )
    except TransferError as exc:
        raise _err(exc) from None


@router.put("/{tid}/chunk", response_model=None, max_body_size=MAX_CHUNK)
async def chunk(
    tid: str,
    request: Request,
    offset: int = Query(ge=0),
    user_id: str = Depends(get_current_user),
    device: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_CHUNK:
        raise HTTPException(413, "chunk too large")
    # The route's max_body_size cuts a body without a Content-Length off at MAX_CHUNK too (ISS-0444).
    data = await request.body()
    try:
        return {"received": await _svc(context).put_chunk(user_id, device, tid, offset, data)}
    except TransferError as exc:
        raise _err(exc) from None


@router.post("/{tid}/finish", response_model=None)
async def finish(
    tid: str,
    user_id: str = Depends(get_current_user),
    device: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> Any:
    try:
        return await _svc(context).finish_upload(user_id, device, tid)
    except TransferError as exc:
        raise _err(exc) from None


@router.get("/{tid}/download")
async def download(
    tid: str,
    request: Request,
    user_id: str = Depends(get_current_user),
    device: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> StreamingResponse:
    try:
        path, size = _svc(context).open_download(user_id, device, tid)
    except TransferError as exc:
        raise _err(exc) from None
    start = 0
    status, headers = 200, {"Accept-Ranges": "bytes", "Content-Type": "application/octet-stream"}
    rng = request.headers.get("range")
    if rng:
        m = _RANGE.match(rng.strip())
        if not m or (int(m.group(1)) >= max(size, 1) and size > 0):
            raise HTTPException(416, "bad range")
        start = int(m.group(1))
        status = 206
        headers["Content-Range"] = f"bytes {start}-{size - 1}/{size}"
    headers["Content-Length"] = str(max(size - start, 0))

    svc = _svc(context)

    async def blocks() -> AsyncIterator[bytes]:
        sent = start
        with open(path, "rb") as f:
            f.seek(start)
            while True:
                if svc.is_paused(tid):  # the owner paused it: end the stream; the device keeps its partial copy
                    return
                b = await asyncio.to_thread(f.read, 1024 * 1024)
                if not b:
                    return
                sent += len(b)
                yield b
                await svc.note_download(tid, sent)  # live progress for the user's app

    return StreamingResponse(blocks(), status_code=status, headers=headers)


@router.post("/{tid}/complete", response_model=None)
async def complete(
    tid: str,
    body: CompleteBody,
    user_id: str = Depends(get_current_user),
    device: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> Any:
    try:
        return await _svc(context).complete(user_id, device, tid, body.saved_as)
    except TransferError as exc:
        raise _err(exc) from None


@router.post("/{tid}/fail", response_model=None)
async def fail(
    tid: str,
    body: FailBody,
    user_id: str = Depends(get_current_user),
    device: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> Any:
    try:
        return await _svc(context).fail(user_id, device, tid, body.reason)
    except TransferError as exc:
        raise _err(exc) from None
