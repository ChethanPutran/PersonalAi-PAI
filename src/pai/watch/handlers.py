"""Capabilities the planner (and agents are NOT given these: ``watch.*`` is not an agent tool) uses to watch a job."""

from __future__ import annotations

import re
from typing import Any, Protocol

from pydantic import ValidationError

from pai.common.extent import COUNTED, counted
from pai.common.ref_match import AmbiguousRef, resolve_ref
from pai.files.placer import PathPlacementError
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.watch.models import LogTarget, ProcessTarget, WatchSpec
from pai.watch.service import WatchService

#: Finished watches ``watch.status`` tells about when none is active.
_LATEST = 3


class _HasDevices(Protocol):
    """What device resolution needs from a service: its device manager."""

    _devices: Any


async def _resolve_device(service: _HasDevices, user_id: str, wanted: str | None, source: str | None) -> str:
    """A device id, or a device NAME the user said ("my server"), or the one the request came from."""
    devices = await service._devices.list_devices(user_id)
    if wanted:
        w = wanted.strip().lower()
        hit = (
            next((d for d in devices if d.id == wanted), None)
            or next((d for d in devices if (d.name or "").lower() == w), None)
            or next((d for d in devices if w in (d.name or "").lower()), None)
        )
        if hit:
            return str(hit.id)
    elif source and any(d.id == source for d in devices):
        return source
    # DeviceInfo.device_type is an enum; an old `d.type` raised AttributeError here and hid the real "which device?" answer.
    names = ", ".join(f"{d.name} ({getattr(d.device_type, 'value', d.device_type)})" for d in devices) or "none"
    raise ValueError(
        ("Which device should I watch it on? " if not wanted else f"I do not know a device called {wanted!r}. ")
        + f"Your devices: {names}."
    )


_SCRIPT_NAME = re.compile(r"[\w./-]+\.(?:py|sh|js|ts|rb|pl|r|jl)", re.IGNORECASE)


def _process_target(process: dict[str, Any]) -> ProcessTarget:
    """The process to look for. A script is found by its command line: its program is the interpreter, so a watch on a
    program called ``train.py`` would never see ``python3 train.py`` (ISS-0517)."""
    # "watch process 4711": a script writes the number where a command belongs. A bare number is a process id.
    for key in ("cmdline_contains", "name"):
        if process.get("pid") is None and str(process.get(key) or "").isdigit():
            process = {**{k: v for k, v in process.items() if k != key}, "pid": int(process[key])}
    name = process.get("name")
    if isinstance(name, str) and _SCRIPT_NAME.fullmatch(name) and not process.get("cmdline_contains"):
        process = {**{k: v for k, v in process.items() if k != "name"}, "cmdline_contains": name}
    return ProcessTarget(**process)


def build_watch_capabilities(service: WatchService) -> list[BuiltinCapability]:
    async def _create(params: dict[str, Any], *, user_id: str, task: Any = None, **_: Any) -> dict[str, Any]:
        source = (getattr(task, "metadata", None) or {}).get("source_device_id")
        device_id = await _resolve_device(service, user_id, params.get("device") or params.get("device_id"), source)
        try:
            process = _process_target(params["process"]) if params.get("process") else None
            log_params = dict(params["log"]) if params.get("log") else None
            if log_params and isinstance(log_params.get("path"), str):
                # "the log in Documents" -> the real path on that device, before the target checks it is absolute
                log_params["path"] = await service.place_path(device_id, log_params["path"])
            log = LogTarget(**log_params) if log_params else None
            spec = WatchSpec(
                process=process,
                log=log,
                interval_seconds=int(params.get("interval_seconds") or 30),
                notify_stall=bool(params.get("notify_stall", True)),
                expires_after_hours=int(params.get("expires_after_hours") or 72),
            )
        except PathPlacementError as exc:
            raise ValueError(exc.problem.message) from exc
        except (ValidationError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid watch: {exc}") from exc
        try:
            view = await service.create(
                user_id, device_id=device_id, name=str(params.get("name") or ""), spec=spec, source_device_id=source
            )
        except PermissionError as exc:
            raise ValueError(str(exc)) from exc
        return {
            **view,
            "hint": "I will notify you when it finishes, fails or looks stuck. Ask me how it is going any time.",
        }

    def _wid(user_id: str, ref: Any) -> str:
        """A watch's id from its id or its name (the planner cannot know the generated id)."""
        try:
            hit = resolve_ref(
                ref, service.list(user_id), id_of=lambda w: w["id"], name_of=lambda w: w.get("name") or "", noun="watch"
            )
        except AmbiguousRef as exc:
            raise ValueError(str(exc)) from exc
        return hit["id"] if hit is not None else str(ref)

    async def _list(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        return {"watches": service.list(user_id, active_only=bool(params.get("active_only", False)))}

    async def _status(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        wid = params.get("watch_id")
        if wid:
            try:
                return service.get(user_id, _wid(user_id, wid))
            except KeyError as exc:
                raise ValueError(str(exc)) from exc
        active, every = service.list(user_id, active_only=True), service.list(user_id)
        rows = active or every[:_LATEST]
        if not rows:
            return {**counted(0, 0), "watches": [], "summary": "You are not watching anything."}
        return {
            **counted(len(rows), len(active or every)),
            "watches": rows,
            "summary": " | ".join(r["summary"] for r in rows),
        }

    async def _stop(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        try:
            return await service.stop(user_id, _wid(user_id, params["watch_id"]))
        except KeyError as exc:
            raise ValueError(str(exc)) from exc

    watch_id = {"watch_id": {"type": "string", "description": "Id (from watch.list) or the watch's name."}}
    _s = {"type": "string"}
    # The view the service returns (spec and last_event are open: they follow the watch kind).
    _view = {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "id": _s,
            "name": _s,
            "device_id": _s,
            "status": _s,
            "condition": _s,
            "summary": _s,
            "progress": {"type": "object", "additionalProperties": True},
            "eta_seconds": {"type": "number"},
            "running_for_seconds": {"type": "integer"},
            "created_at": _s,
            "last_checked_at": _s,
            "finished_at": _s,
        },
    }
    _views = {"type": "object", "properties": {"watches": {"type": "array", "items": _view}, "summary": _s}}
    return [
        BuiltinCapability(
            id="watch.create",
            description=(
                "Watch a long-running job on one of the user's devices (a model training run, a build, a download, "
                "a server process) and notify the user when it finishes, fails or gets stuck. Look at a `process` "
                "(pid, program name, or part of its command line) and/or a `log` file (patterns that mean done or "
                "failed, and an optional progress pattern with named groups like (?P<step>\\d+)/(?P<total>\\d+) "
                "so the user can ask how far it is). The device checks it locally every `interval_seconds` "
                "(default 30); nothing is polled from here. Use this for 'tell me when X finishes/crashes' and "
                "'keep an eye on X'. `device` is the device's name (or id); leave it out for the device the request "
                "came from."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Short label, e.g. 'LLM training'."},
                    "device": {"type": "string", "description": "Device name or id where the job runs."},
                    "process": {
                        "type": "object",
                        "description": (
                            "A script or command: `cmdline_contains` ('train.py'); a program: `name` ('python3'); `pid` only "
                            "if the user gave it. This and/or 'log'."
                        ),
                        "properties": {
                            "pid": {"type": "integer"},
                            "name": {"type": "string"},
                            "cmdline_contains": {"type": "string", "description": "e.g. 'train.py'"},
                        },
                        "additionalProperties": False,
                    },
                    "log": {
                        "type": "object",
                        "description": (
                            "The log file to read on the device: absolute path (or ~), done/error regexes (each "
                            "list capped), an optional progress regex and a stall alert (30 s to 7 days)."
                        ),
                        "properties": {
                            "path": {"type": "string", "description": "Absolute path of the log file."},
                            "done_patterns": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Regexes meaning it finished.",
                            },
                            "error_patterns": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Regexes meaning it failed. Default: Traceback, CUDA out of memory...",
                            },
                            "progress_pattern": {
                                "type": "string",
                                "description": "Regex with named groups, for status.",
                            },
                            "stall_seconds": {
                                "type": "integer",
                                "description": "Alert if the log is silent this long.",
                            },
                        },
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                    "interval_seconds": {
                        "type": "integer",
                        "default": 30,
                        "description": "How often the device checks, in seconds (5 to 3600, default 30).",
                    },
                    "notify_stall": {
                        "type": "boolean",
                        "default": True,
                        "description": "Notify when the job looks stuck (default true).",
                    },
                    "expires_after_hours": {
                        "type": "integer",
                        "default": 72,
                        "description": "Stop watching after this many hours (1 to 720, default 72).",
                    },
                },
            },
            output=_view,
            handler=_create,
        ),
        BuiltinCapability(
            id="watch.status",
            description=(
                "How a watched job is going right now (running or not, progress such as step and loss, when "
                "the log was last written, any failure). Use it for 'how is my training going?'. With no "
                "watch_id it reports all active watches."
            ),
            parameters={"type": "object", "properties": watch_id},
            output={
                **_view,
                "properties": {**_view["properties"], **COUNTED, "watches": {"type": "array", "items": _view}},
            },
            handler=_status,
        ),
        BuiltinCapability(
            id="watch.list",
            description=(
                "List the user's watches, newest first, active and finished: id, name, device, status, condition, "
                "a one-line summary, progress and timings."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "active_only": {
                        "type": "boolean",
                        "description": "Only watches still running (default false: finished ones too).",
                    }
                },
            },
            output=_views,
            handler=_list,
        ),
        BuiltinCapability(
            id="watch.stop",
            description=(
                "Stop watching a job (by watch id or name): the device stops checking it and no more notifications "
                "come. The job itself keeps running; returns the watch as it ends."
            ),
            parameters={"type": "object", "properties": watch_id, "required": ["watch_id"]},
            output=_view,
            handler=_stop,
            # A wrong pick by a model would silently end the notifications the user is waiting for.
            requires_confirmation=True,
            confirmation_reason="Stops watching the job: no more notifications will come. The job keeps running.",
        ),
    ]
