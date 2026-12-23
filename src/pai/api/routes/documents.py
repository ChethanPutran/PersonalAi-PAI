"""Document index API: devices upload text chunks of files the user allowed; the backend embeds and searches.

A device can only write its OWN chunks (X-PAI-Device-Id must equal the device), and only while the user has
turned "index documents" on in the files plugin settings. Search follows the remote-use rule.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from pai.api.dependencies import get_current_user, get_source_device_id
from pai.app_context import PAIAppContext, get_app_context
from pai.documents.index import Chunk, IndexedFile, IndexError_
from pai.documents.uploads import MAX_FILE_BYTES, DocumentUploads, UploadError

router = APIRouter(prefix="/documents", tags=["documents"])


class ChunkIn(BaseModel):
    text: str
    page: int | None = None


class FileIn(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    mtime: float = 0.0
    size: int = 0
    chunks: list[ChunkIn] = Field(default_factory=list)
    # 0 (default): replace the file's chunks. N > 0: append these as chunks N.. and keep the existing ones, so a file
    # longer than one request can be sent in parts (the first part has start 0).
    start: int = Field(default=0, ge=0, le=100_000)


class IndexRequest(BaseModel):
    device_id: str
    files: list[FileIn]


class RemoveRequest(BaseModel):
    device_id: str
    paths: list[str] = Field(default_factory=list)
    prefix: str | None = None


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    device_id: str | None = None
    limit: int = Field(default=5, ge=1, le=20)


def _service(context: PAIAppContext) -> Any:
    svc = getattr(context.orchestrator, "documents", None)
    if svc is None:
        raise HTTPException(503, "Document search is not available on this server")
    return svc


async def _owned(context: PAIAppContext, user_id: str, device_id: str) -> None:
    device = await context.orchestrator.device_manager.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, f"Device '{device_id}' not found")


@router.post("/index", response_model=None)
async def index_files(
    payload: IndexRequest,
    user_id: str = Depends(get_current_user),
    source_device_id: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> Any:
    svc = _service(context)
    await _owned(context, user_id, payload.device_id)
    if source_device_id != payload.device_id:
        raise HTTPException(
            403, {"code": "device_only", "message": "Only a device can add its own files to the index."}
        )
    policy = await svc.policy_for(payload.device_id)
    if policy is None:
        raise HTTPException(
            409,
            {
                "code": "indexing_off",
                "message": "Turn on 'Index documents' in this device's Files plugin settings first.",
            },
        )
    try:
        return await svc.index.replace_files(
            user_id,
            payload.device_id,
            [
                IndexedFile(f.path, f.mtime, f.size, [Chunk(c.text, c.page) for c in f.chunks], f.start)
                for f in payload.files
            ],
            policy=policy,
        )
    except IndexError_ as exc:
        raise HTTPException(413, {"code": "index_limit", "message": str(exc)}) from exc


@router.post("/remove", response_model=None)
async def remove_files(
    payload: RemoveRequest, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """Remove chunks (exact paths, a folder prefix, or everything of the device). Owner from anywhere:
    deleting your own index data needs no extra switch."""
    svc = _service(context)
    await _owned(context, user_id, payload.device_id)
    return {"removed": await svc.index.remove(user_id, payload.device_id, paths=payload.paths, prefix=payload.prefix)}


@router.get("/status", response_model=None)
async def status(
    device_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    svc = _service(context)
    await _owned(context, user_id, device_id)
    return {
        **await svc.index.status(user_id, device_id),
        "indexing_enabled": await svc.policy_for(device_id) is not None,
    }


@router.get("/files", response_model=None)
async def indexed_files(
    device_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    """path -> {mtime, size} already indexed, so a device can send only what changed."""
    svc = _service(context)
    await _owned(context, user_id, device_id)
    return {"device_id": device_id, "files": await svc.index.indexed_files(user_id, device_id)}


@router.post("/search", response_model=None)
async def search(
    payload: SearchRequest,
    user_id: str = Depends(get_current_user),
    source_device_id: str | None = Depends(get_source_device_id),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    svc = _service(context)
    if payload.device_id:
        await _owned(context, user_id, payload.device_id)
    results = await svc.search(
        user_id, payload.query, source_device_id=source_device_id, limit=payload.limit, device_id=payload.device_id
    )
    return {"query": payload.query, "results": results}


# ============================================================
# Files uploaded to the backend (list, upload, index / stop / cancel, remove from index, delete)
# ============================================================


def _uploads(context: PAIAppContext) -> DocumentUploads:
    svc = getattr(context.orchestrator, "documents", None)
    uploads = getattr(svc, "uploads", None)
    if uploads is None:
        raise HTTPException(503, "Document uploads are not available on this server")
    return uploads


def _up_err(exc: UploadError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


@router.get("/uploads")
async def list_uploads(
    user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    return {"files": _uploads(context).list(user_id), "max_file_bytes": MAX_FILE_BYTES}


@router.post("/uploads", response_model=None, max_body_size=MAX_FILE_BYTES)
async def upload_file(
    request: Request,
    filename: str = Query(min_length=1, max_length=300),
    user_id: str = Depends(get_current_user),
    context: PAIAppContext = Depends(get_app_context),
) -> Any:
    """The raw file bytes are the body (``?filename=report.pdf``). Nothing is indexed until you start it.

    The body is written to disk as it arrives, never held whole in memory, and cut off at the size cap even without a
    Content-Length (ISS-0182, ISS-0444); the user's space quota and concurrent-upload limit are checked by the service.
    """
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_FILE_BYTES:
        raise HTTPException(413, f"the file is larger than the {MAX_FILE_BYTES // (1024 * 1024)} MB limit")
    try:
        return await _uploads(context).upload_stream(
            user_id,
            filename,
            request.stream(),
            declared_size=int(declared) if declared and declared.isdigit() else None,
        )
    except UploadError as exc:
        raise _up_err(exc) from None


@router.get("/uploads/{doc_id}", response_model=None)
async def get_upload(
    doc_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> Any:
    try:
        return _uploads(context).get(user_id, doc_id)
    except UploadError as exc:
        raise _up_err(exc) from None


_MEDIA = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "csv": "text/csv",
}


@router.get("/uploads/{doc_id}/download")
async def download_upload(
    doc_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> Response:
    """The file itself, for its owner only (open an Excel log PAI keeps for you). Always a download, never rendered."""
    try:
        rec, path = _uploads(context).locate(user_id, doc_id)
    except UploadError as exc:
        raise _up_err(exc) from None
    ascii_name = "".join(c if c.isascii() and c not in '"\\;' else "_" for c in rec["filename"]) or "file"
    return Response(
        content=path.read_bytes(),
        media_type=_MEDIA.get(rec["ext"], "application/octet-stream"),
        headers={
            "Content-Disposition": f'attachment; filename="{ascii_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


def _action(name: str) -> Callable[..., Awaitable[Any]]:
    async def handler(
        doc_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
    ) -> Any:
        try:
            return await getattr(_uploads(context), name)(user_id, doc_id)
        except UploadError as exc:
            raise _up_err(exc) from None

    handler.__name__ = f"upload_{name}"
    return handler


router.add_api_route("/uploads/{doc_id}/index", _action("start"), methods=["POST"], response_model=None)
router.add_api_route("/uploads/{doc_id}/stop", _action("stop"), methods=["POST"], response_model=None)
router.add_api_route("/uploads/{doc_id}/cancel", _action("cancel"), methods=["POST"], response_model=None)
router.add_api_route("/uploads/{doc_id}/unindex", _action("unindex"), methods=["POST"], response_model=None)


@router.delete("/uploads/{doc_id}", status_code=204, response_model=None)
async def delete_upload(
    doc_id: str, user_id: str = Depends(get_current_user), context: PAIAppContext = Depends(get_app_context)
) -> None:
    try:
        await _uploads(context).delete(user_id, doc_id)
    except UploadError as exc:
        raise _up_err(exc) from None
