"""Capabilities the planner uses to move a file between the user's devices (``transfer.*``; never an agent tool)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.transfer.artifacts import ArtifactError, ArtifactStore
from pai.transfer.service import SERVER, TransferError, TransferService, clean_filename
from pai.watch.builtins import _resolve_device


async def _device_id(service: TransferService, user_id: str, wanted: str | None, source: str | None, what: str) -> str:
    try:
        return await _resolve_device(service, user_id, wanted, source)
    except ValueError as exc:
        raise ValueError(str(exc).replace("watch it on", f"use as the {what}")) from exc


_S = {"type": "string"}
# The view the service returns for one transfer (see TransferService.view).
_TRANSFER = {
    "type": "object",
    "additionalProperties": True,
    "properties": {
        "id": _S,
        "status": _S,
        "from_device": _S,
        "to_device": _S,
        "from_name": _S,
        "to_name": _S,
        "filename": _S,
        "size": {"type": "integer"},
        "received": {"type": "integer"},
        "saved_as": {"description": "path on the destination, or the server-held file id"},
        "error": _S,
        "summary": _S,
        "hint": _S,
    },
}
_TRANSFERS = {
    "type": "object",
    "properties": {"transfers": {"type": "array", "items": _TRANSFER}, "summary": _S},
    "additionalProperties": True,
}


def build_transfer_capabilities(
    service: TransferService, artifacts: ArtifactStore | None = None
) -> list[BuiltinCapability]:
    async def _send(params: dict[str, Any], *, user_id: str, task: Any = None, **_: Any) -> dict[str, Any]:
        source = (getattr(task, "metadata", None) or {}).get("source_device_id")
        to_device = await _device_id(service, user_id, params.get("to_device"), None, "destination")
        wanted_from = str(params.get("from_device") or "").strip().lower()
        from_device = (
            SERVER
            if wanted_from == SERVER
            else await _device_id(service, user_id, params.get("from_device"), source, "source")
        )
        try:
            view = await service.create(
                user_id,
                from_device=from_device,
                to_device=to_device,
                path=str(params.get("path") or ""),
                dest_path=params.get("dest_path") or None,
                source_device_id=source,
            )
        except TransferError as exc:
            raise ValueError(str(exc)) from exc
        return {
            **view,
            "hint": "It is being copied now; I will notify you when it arrives. Ask me for the status any time.",
        }

    async def _stage(params: dict[str, Any], *, user_id: str, task: Any = None, **_: Any) -> dict[str, Any]:
        source = (getattr(task, "metadata", None) or {}).get("source_device_id")
        from_device = await _device_id(service, user_id, params.get("from_device"), source, "source")
        try:
            view = await service.create(
                user_id,
                from_device=from_device,
                to_device=SERVER,
                path=str(params.get("path") or ""),
                source_device_id=source,
            )
        except TransferError as exc:
            raise ValueError(str(exc)) from exc
        return {**view, "hint": "It is being copied to the server for a task; saved_as is the id the task uses."}

    async def _inspect(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        try:
            art = artifacts.get(user_id, str(params.get("file") or ""))
        except ArtifactError as exc:
            raise ValueError(str(exc)) from exc
        return {"name": art.name, "size_bytes": art.size, "media_type": art.media_type, "sha256": art.sha256}

    def _origin(task: Any, capability: str) -> dict[str, Any]:
        """Which task (and request) made a file, for the admin view. The scheduler's key is `<request_id>:<spec id>`."""
        key = str(getattr(task, "idempotency_key", None) or "")
        request_id, _, spec_id = key.partition(":")
        return {
            "capability": capability,
            "task_id": getattr(task, "id", None),
            "task_name": getattr(task, "name", None),
            "spec_id": spec_id or None,
            "request_id": request_id or None,
        }

    async def _create(params: dict[str, Any], *, user_id: str, task: Any = None, **_: Any) -> dict[str, Any]:
        name = clean_filename(str(params.get("name") or ""))
        parts = [params.get("content")] + [params.get(f"content_{i}") for i in range(2, 6)]
        parts = [p for p in parts if p is not None]
        if not parts or not all(isinstance(p, str) for p in parts):
            raise ValueError("content must be text")
        content = "\n\n".join(parts)  # content_2..content_5 are appended after a blank line
        try:
            art = artifacts.create(user_id, content.encode("utf-8"), name=name, origin=_origin(task, "artifact.create"))
        except ArtifactError as exc:
            raise ValueError(str(exc)) from exc
        return {
            "file": art.id,
            "name": art.name,
            "size_bytes": art.size,
            "media_type": art.media_type,
            "sha256": art.sha256,
            "hint": 'The file is held by the server for about an hour. A later task can take it as {"$ref": {"task": "<id>"}}.',
        }

    async def _status(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        tid = params.get("transfer_id")
        try:
            if tid:
                return service.get(user_id, str(tid))
        except TransferError as exc:
            raise ValueError(str(exc)) from exc
        rows = service.list(user_id)[:5]
        return {"transfers": rows, "summary": " | ".join(r["summary"] for r in rows) or "No transfers yet."}

    async def _cancel(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        try:
            return await service.cancel(user_id, str(params["transfer_id"]))
        except TransferError as exc:
            raise ValueError(str(exc)) from exc

    tid = {"transfer_id": {"type": "string"}}
    return [
        BuiltinCapability(
            id="transfer.send",
            description=(
                "Copy a file from one of the user's devices to another (e.g. a trained model or a log from the server to "
                "the phone or the desktop). `path` is the file on the source device; `from_device` is the device that "
                "has it (name or id; leave out for the device the request came from) and `to_device` where it should "
                "arrive. The file is saved on the destination in 'PAI Transfers' unless `dest_path` (a folder or file "
                "path there) is given, and never overwrites an existing file. Both devices must be online. Not for "
                "folders: one file at a time."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path of the file on the source device."},
                    "to_device": {"type": "string", "description": "Destination device name or id."},
                    "from_device": {
                        "type": "string",
                        "description": "Source device name or id (default: this request's device).",
                    },
                    "dest_path": {
                        "type": "string",
                        "description": "Folder or file path on the destination (optional).",
                    },
                },
                "required": ["path", "to_device"],
            },
            output=_TRANSFER,
            handler=_send,
            requires_confirmation=True,
            confirmation_reason="Copy a file from one of your devices to another",
        ),
        BuiltinCapability(
            id="transfer.stage",
            description=(
                "Copy a file from one of the user's devices to the SERVER so a server-side task can use it. Only for "
                "that; to move a file to another device use transfer.send. `saved_as` in the result is the id of the "
                "server-held file (it expires after about an hour)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path of the file on the source device."},
                    "from_device": {
                        "type": "string",
                        "description": "Source device name or id (default: this request's device).",
                    },
                },
                "required": ["path"],
            },
            output=_TRANSFER,
            handler=_stage,
            requires_confirmation=True,
            confirmation_reason="Copy a file from one of your devices to the server",
        ),
        BuiltinCapability(
            id="transfer.status",
            description="How a file transfer between devices is going (uploading, waiting, arrived, failed). With no id: the latest ones.",
            parameters={"type": "object", "properties": tid},
            output={**_TRANSFER, "properties": {**_TRANSFERS["properties"], **_TRANSFER["properties"]}},
            handler=_status,
        ),
        BuiltinCapability(
            id="transfer.cancel",
            description="Cancel a file transfer that is still in progress.",
            parameters={"type": "object", "properties": tid, "required": ["transfer_id"]},
            output=_TRANSFER,
            handler=_cancel,
        ),
    ] + (
        [
            BuiltinCapability(
                id="artifact.create",
                description=(
                    "Make a text file on the server (a report, a script, a list, notes) and keep it for about an hour so "
                    "later tasks can use it. To get it onto a device, a later files.* task takes it as a reference "
                    '(e.g. files.copy with source {"$ref": {"task": "<id>"}} and a destination); the user is '
                    "asked before it is copied there. To send it to another device, transfer.send takes it as `path`: "
                    '{"$ref": {"task": "<id>"}} with `to_device` written in the plan (the user is asked every time). Not saved anywhere permanent. Text only, up to 256 KiB.'
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "File name, e.g. report.txt."},
                        "content": {"type": "string", "description": "The text to write."},
                        **{
                            f"content_{i}": {
                                "type": "string",
                                "description": (
                                    "More text, added after a blank line. Use it to build one file from several earlier results: each "
                                    'of content, content_2 ... content_5 may be its own whole-value {"$ref": ...} (never put a $ref '
                                    "inside a longer string)."
                                ),
                            }
                            for i in range(2, 6)
                        },
                    },
                    "required": ["name", "content"],
                },
                output={
                    "type": "object",
                    "properties": {
                        "file": {"type": "string", "description": "the file; reference the whole task"},
                        "name": {"type": "string"},
                        "size_bytes": {"type": "integer"},
                        "media_type": {"type": "string"},
                        "sha256": {"type": "string"},
                    },
                },
                handler=_create,
            ),
            BuiltinCapability(
                id="artifact.inspect",
                description='Name, size, media type and sha256 of a file an earlier task produced (e.g. a photo) once it is on the server. `file` takes a file from an earlier task: {"$ref": {"task": "<id>"}}.',
                parameters={
                    "type": "object",
                    "properties": {
                        "file": {"type": "string", "x-pai-kind": "file", "description": "A file from an earlier task."}
                    },
                    "required": ["file"],
                },
                output={
                    "type": "object",
                    "properties": {"name": _S, "size_bytes": {"type": "integer"}, "media_type": _S, "sha256": _S},
                },
                handler=_inspect,
            ),
        ]
        if artifacts is not None
        else []
    )


from pai.orchestration.builtin_plugins import BuiltinPlugin  # noqa: E402  (declared last: the factory is above)


def _only(prefix: str) -> Callable[[Mapping[str, Any]], list[BuiltinCapability]]:
    def build(deps: Mapping[str, Any]) -> list[BuiltinCapability]:
        return [
            c
            for c in build_transfer_capabilities(deps["transfer_service"], deps.get("artifact_store"))
            if c.id.startswith(prefix)
        ]

    return build


# Two families from one factory: moving files between devices, and files the server holds for tasks.
TRANSFER_PLUGIN = BuiltinPlugin(
    id="transfer",
    title="File transfer",
    requires=("transfer_service",),
    build=_only("transfer."),
    keywords="transfer send move copy file files share deliver upload download sync phone laptop desktop server device model checkpoint log from to between",
)
ARTIFACT_PLUGIN = BuiltinPlugin(
    id="artifact",
    title="Server-held files",
    requires=("transfer_service", "artifact_store"),
    build=_only("artifact."),
    keywords="create make write generate compose draft report summary summarize notes text file save produce",
)
