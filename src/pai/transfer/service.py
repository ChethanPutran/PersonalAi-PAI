"""The transfer broker: one record per transfer, a private blob file while it is in flight."""
from __future__ import annotations

import asyncio
import functools
import hashlib
import inspect
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, Tuple

from loguru import logger

from pai.observability.tracer import get_tracer, lifecycle_trace_id

MAX_BYTES = 1024 ** 3                        # 1 GiB per file
MAX_CHUNK = 16 * 1024 * 1024                 # one PUT
MAX_ACTIVE_PER_USER = 5
SERVER = "server"                           # destination of a transfer that ends in the ArtifactStore
KEEP_FINISHED_PER_USER = 50
READY_TTL = timedelta(minutes=30)            # uploaded but not picked up
IDLE_TTL = timedelta(minutes=15)             # no progress while uploading / downloading
ID_RE = re.compile(r"^xfer_[0-9a-f]{16}$")

ACTIVE = ("requested", "uploading", "ready", "downloading")
DONE = ("done", "failed", "cancelled", "expired")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TransferError(Exception):
    """A refusal with a plain-words message and an HTTP-ish status for the route."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class Notifier(Protocol):
    async def notify(self, user_id: str, title: str, body: str, data: Dict[str, Any]) -> None: ...


def clean_filename(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = "".join(ch for ch in base if ch.isprintable() and ch not in '<>:"|?*')[:200].strip(". ")
    return base or "file"


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def human_rate(bps: float) -> str:
    return f"{human_size(int(bps))}/s"


def human_duration(seconds: float) -> str:
    s = int(max(seconds, 0))
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{s // 60} min {s % 60:02d} s" if s < 600 else f"{s // 60} min"
    return f"{s // 3600} h {(s % 3600) // 60} min"


PUSH_EVERY_SECONDS = 1.0         # live progress frames per transfer, at most
RATE_WINDOW_SECONDS = 2.0


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _traced(name: str):
    """Run a transfer command as a span of that transfer's own trace (no-op when the transfer is unknown)."""
    def deco(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        async def wrapper(self, *args, **kwargs):
            rec = self._t.get(sig.bind(self, *args, **kwargs).arguments.get("tid"))
            if rec is None:
                return await fn(self, *args, **kwargs)
            tracer = get_tracer()
            rec["_in_span"] = True
            try:
                with tracer.resume(lifecycle_trace_id("transfer", rec["id"])):
                    async with tracer.span(name, transfer_id=rec["id"]) as span:
                        try:
                            return await fn(self, *args, **kwargs)
                        finally:
                            span.set_attribute("transfer_status", rec["status"])
                            span.set_attribute("received_bytes", rec.get("received"))
                            span.set_attribute("chunk_count", rec.get("_chunks", 0))
            finally:
                rec.pop("_in_span", None)
                self._close_trace(rec)
        return wrapper
    return deco


class TransferService:
    @property
    def artifacts(self) -> Any:
        """The ArtifactStore (files the server holds for tasks), or None."""
        return self._artifacts

    def __init__(self, *, directory: Path, devices: Any, notifier: Optional[Notifier] = None,
                 clock: Callable[[], datetime] = utcnow, max_bytes: int = MAX_BYTES,
                 has_files_plugin: Optional[Callable[[str], Awaitable[bool]]] = None,
                 artifacts: Any = None) -> None:
        self._dir = Path(directory)
        self._artifacts = artifacts        # ArtifactStore: where a transfer TO THE SERVER ends (create_to_server)
        # device id -> is the Files plugin installed there? None = not checked here (the devices still check).
        self._has_files_plugin = has_files_plugin
        self._devices = devices            # DeviceManager: get, is_connected, send, list_devices
        self._notifier = notifier
        self._clock = clock
        self._max = max_bytes
        self._t: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._loop_task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for f in self._dir.glob("xfer_*.part"):          # left over from before a restart: nobody can resume these
            f.unlink(missing_ok=True)
        self._loop_task = asyncio.create_task(self._sweep_loop(), name="transfer.sweep")

    async def shutdown(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)

    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("transfer sweep failed")

    # ------------------------------------------------------------------ views
    def _blob(self, tid: str) -> Path:
        if not ID_RE.match(tid):
            raise TransferError("transfer not found", 404)
        return self._dir / f"{tid}.part"

    def timing(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        """Live numbers: how far, how fast, how long so far, how long to go."""
        now = self._clock()
        size, received, down = rec.get("size"), rec["received"], rec["down_sent"]
        status, speed = rec["status"], rec.get("speed")
        end = rec.get("finished_at") or now
        elapsed = max((end - rec["started_at"]).total_seconds(), 0.0)
        percent: Optional[float] = None
        if status == "done":
            percent = 100.0
        elif size:
            percent = round(min(99.9, (received + down) * 100 / (2 * size)), 1)      # half the work is each leg
        eta: Optional[float] = None
        if status in ("uploading", "downloading") and size and speed and speed > 0:
            remaining = (size - received) + size if status == "uploading" else size - down
            eta = round(max(remaining, 0) / speed)
        return {"percent": percent, "speed_bps": round(speed) if speed and status in ("uploading", "downloading") else None,
                "eta_seconds": eta, "elapsed_seconds": round(elapsed, 1), "uploaded": received, "downloaded": down,
                "started_at": rec["started_at"].isoformat(),
                "finished_at": rec["finished_at"].isoformat() if rec.get("finished_at") else None}

    def view(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        return {k: rec[k] for k in ("id", "status", "from_device", "to_device", "from_name", "to_name", "path",
                                    "filename", "size", "received", "saved_as", "error")} | {
            "created_at": rec["created_at"].isoformat(), **self.timing(rec),
            "summary": self.summary(rec)}

    def summary(self, rec: Dict[str, Any]) -> str:
        name, size = rec.get("filename") or os.path.basename(rec["path"]), rec.get("size")
        route = f"{rec['from_name']} → {rec['to_name']}"
        s = rec["status"]
        t = self.timing(rec)
        live = ""
        if s in ("uploading", "downloading"):
            bits = [f"{t['percent']:.0f}%"] if t["percent"] is not None else []
            if t["speed_bps"]:
                bits.append(human_rate(t["speed_bps"]))
            if t["eta_seconds"] is not None:
                bits.append(f"about {human_duration(t['eta_seconds'])} left")
            live = " · " + " · ".join(bits) if bits else ""
        if s == "requested":
            return f"{name}: waiting for {rec['from_name']} to start sending ({route})"
        if s == "uploading":
            return f"{name}: uploading from {rec['from_name']}{live} ({route}; {human_duration(t['elapsed_seconds'])} so far)"
        if s == "ready":
            return f"{name}: uploaded, waiting for {rec['to_name']} to pick it up"
        if s == "downloading":
            return f"{name}: {rec['to_name']} is downloading it{live} ({human_duration(t['elapsed_seconds'])} so far)"
        if s == "done":
            took = t["elapsed_seconds"]
            avg = f", {human_rate((size or 0) / took)} on average" if took >= 1 and size else ""
            return (f"{name} ({human_size(size or 0)}) arrived on {rec['to_name']} in {human_duration(took)}{avg}"
                    + (f" as {rec['saved_as']}" if rec.get("saved_as") else ""))
        if s == "failed":
            return f"{name}: failed ({rec.get('error') or 'unknown reason'})"
        return f"{name}: {s}"

    def _tick(self, rec: Dict[str, Any], phase: str, done: int) -> None:
        """Keep a rolling transfer speed (bytes/s over the last couple of seconds of THIS leg)."""
        now = self._clock()
        w = rec.get("_win")
        if w is None or w[0] != phase:
            rec["_win"], rec["speed"] = (phase, now, done), None
            return
        _, t0, b0 = w
        dt = (now - t0).total_seconds()
        if dt >= RATE_WINDOW_SECONDS or (rec.get("speed") is None and dt >= 0.5 and done > b0):
            rec["speed"] = max(done - b0, 0) / dt
            if dt >= RATE_WINDOW_SECONDS:
                rec["_win"] = (phase, now, done)

    async def _push(self, rec: Dict[str, Any], *, force: bool = False) -> None:
        """Live status to the owner's connected devices: ``{"type": "transfer.progress", "transfer": {...}}``.
        At most one a second per transfer unless the status changed."""
        now = self._clock()
        last = rec.get("_pushed_at")
        if not force and last is not None and (now - last).total_seconds() < PUSH_EVERY_SECONDS:
            return
        rec["_pushed_at"] = now
        try:
            frame = {"type": "transfer.progress", "transfer": self.view(rec)}
            for d in await self._devices.list_devices(rec["user_id"]):
                if await self._devices.is_connected(d.id):
                    await self._devices.send(d.id, frame)
        except Exception as exc:                          # one dead socket must not stop the transfer
            logger.debug("transfer progress push failed: {}", exc)

    async def note_download(self, tid: str, sent: int) -> None:
        """The destination has been sent ``sent`` bytes so far (called as the download streams)."""
        rec = self._t.get(tid)
        if rec is None:
            return
        rec["down_sent"] = sent
        rec["updated_at"] = self._clock()
        self._tick(rec, "down", sent)
        await self._push(rec)

    def _open_trace(self, rec: Dict[str, Any], route: str) -> None:
        """One trace per transfer, across every request the two devices and the app make about it."""
        rec["_trace_at"] = get_tracer().open_lifecycle(
            lifecycle_trace_id("transfer", rec["id"]), "transfer.run",
            {"user_id": rec["user_id"], "transfer_id": rec["id"], "from_device_id": rec["from_device"],
             "to_device_id": rec["to_device"], "route": route})

    def _close_trace(self, rec: Dict[str, Any]) -> None:
        closing = rec.pop("_closing", None)
        if closing is None:
            return
        get_tracer().close_lifecycle(
            lifecycle_trace_id("transfer", rec["id"]), "transfer.run", started_at=rec.get("_trace_at"),
            error=closing["error"], status=closing["status"],
            attributes={"transfer_status": closing["transfer_status"], "size_bytes": rec.get("size"),
                        "received_bytes": rec.get("received"), "chunk_count": rec.get("_chunks", 0)})

    def _own(self, user_id: str, tid: str) -> Dict[str, Any]:
        rec = self._t.get(tid)
        if rec is None or rec["user_id"] != user_id:
            raise TransferError("transfer not found", 404)               # same answer for "missing" and "not yours"
        return rec

    def list(self, user_id: str) -> List[Dict[str, Any]]:
        rows = sorted((r for r in self._t.values() if r["user_id"] == user_id), key=lambda r: r["created_at"], reverse=True)
        return [self.view(r) for r in rows]

    def get(self, user_id: str, tid: str) -> Dict[str, Any]:
        return self.view(self._own(user_id, tid))

    # ------------------------------------------------------------------ commands
    async def _device(self, user_id: str, device_id: str, what: str):
        d = await self._devices.get(device_id)
        if d is None or getattr(d, "user_id", None) != user_id:
            raise TransferError(f"{what} device not found", 404)
        return d

    async def create(self, user_id: str, *, from_device: str, to_device: str, path: str,
                     dest_path: Optional[str] = None, source_device_id: Optional[str] = None) -> Dict[str, Any]:
        from pai.security.remote_access import remote_access_denial
        if from_device == SERVER:
            return await self._create_from_server(user_id, art_id=path, to_device=to_device, dest_path=dest_path,
                                                  source_device_id=source_device_id)
        to_server = to_device == SERVER
        if to_server and (self._artifacts is None or dest_path):
            raise TransferError("this server cannot hold files for tasks", 409)
        if from_device == to_device:
            raise TransferError("pick two different devices")
        if not path or "\x00" in path or ".." in path.replace("\\", "/").split("/") or not path.startswith(("/", "~")):
            raise TransferError("the path must be absolute (or start with ~) and must not contain '..'")
        if dest_path and ("\x00" in dest_path or ".." in dest_path.replace("\\", "/").split("/")):
            raise TransferError("the destination path must not contain '..'")
        src = await self._device(user_id, from_device, "source")
        dst = None if to_server else await self._device(user_id, to_device, "destination")
        # Reading on one device and writing on another is acting on both: each needs its own owner's opt-in
        # unless the request comes from that very device.
        for dev_id in ((from_device,) if to_server else (from_device, to_device)):
            denial = await remote_access_denial(self._devices, user_id=user_id, target_device_id=dev_id,
                                                source_device_id=source_device_id, kind="invoke")
            if denial is not None:
                raise TransferError(denial.message, 403)
        for dev, role in ((src, "source"),) if to_server else ((src, "source"), (dst, "destination")):
            if not await self._devices.is_connected(dev.id):
                raise TransferError(f"{getattr(dev, 'name', role)} is offline: both devices must be online to transfer", 409)
        if self._has_files_plugin is not None:
            for dev, role in ((src, "source"),) if to_server else ((src, "source"), (dst, "destination")):
                if not await self._has_files_plugin(dev.id):
                    raise TransferError(
                        f"{getattr(dev, 'name', role)} does not have the Files plugin: file sharing needs it on both "
                        "devices. Install and enable it there first (Plugins > Files).", 409)
        async with self._lock:
            if sum(1 for r in self._t.values() if r["user_id"] == user_id and r["status"] in ACTIVE) >= MAX_ACTIVE_PER_USER:
                raise TransferError(f"you already have {MAX_ACTIVE_PER_USER} transfers in progress; wait for one to finish")
            now = self._clock()
            rec = {"id": f"xfer_{uuid.uuid4().hex[:16]}", "user_id": user_id, "from_device": from_device,
                   "to_device": to_device, "from_name": getattr(src, "name", "source"), "to_name": "the server" if to_server else getattr(dst, "name", "destination"),
                   "path": path, "dest_path": dest_path, "status": "requested", "filename": None, "size": None,
                   "sha256": None, "received": 0, "saved_as": None, "error": None,
                   "created_at": now, "updated_at": now, "started_at": now, "finished_at": None,
                   "down_sent": 0, "speed": None, "_win": None, "_pushed_at": None}
            self._t[rec["id"]] = rec
            self._open_trace(rec, "device_to_server" if to_server else "device_to_device")
        try:
            await self._devices.send(from_device, {"type": "transfer.upload", "transfer_id": rec["id"], "path": path,
                                                   "max_bytes": self._max})
        except Exception as exc:
            await self._finish(rec, "failed", f"could not reach {rec['from_name']}: {exc}", notify=False)
            raise TransferError(f"could not reach {rec['from_name']}", 409) from exc
        return self.view(rec)

    async def _create_from_server(self, user_id: str, *, art_id: str, to_device: str, dest_path: Optional[str],
                                  source_device_id: Optional[str]) -> Dict[str, Any]:
        """A file the server holds (an ArtifactStore entry) goes to one of the user's devices: only the download leg."""
        from pai.security.remote_access import remote_access_denial
        from pai.transfer.artifacts import ArtifactError
        if self._artifacts is None:
            raise TransferError("this server cannot hold files for tasks", 409)
        if to_device == SERVER:
            raise TransferError("pick two different devices")
        if dest_path and ("\x00" in dest_path or ".." in dest_path.replace("\\", "/").split("/")):
            raise TransferError("the destination path must not contain '..'")
        try:
            art = self._artifacts.get(user_id, art_id)               # owner checked: someone else's id is "not found"
        except ArtifactError as exc:
            raise TransferError(str(exc), 404) from exc
        dst = await self._device(user_id, to_device, "destination")
        denial = await remote_access_denial(self._devices, user_id=user_id, target_device_id=to_device,
                                            source_device_id=source_device_id, kind="invoke")
        if denial is not None:
            raise TransferError(denial.message, 403)
        if not await self._devices.is_connected(dst.id):
            raise TransferError(f"{getattr(dst, 'name', 'destination')} is offline: it must be online to receive a file", 409)
        if self._has_files_plugin is not None and not await self._has_files_plugin(dst.id):
            raise TransferError(
                f"{getattr(dst, 'name', 'destination')} does not have the Files plugin: receiving a file needs it. "
                "Install and enable it there first (Plugins > Files).", 409)
        async with self._lock:
            if sum(1 for r in self._t.values() if r["user_id"] == user_id and r["status"] in ACTIVE) >= MAX_ACTIVE_PER_USER:
                raise TransferError(f"you already have {MAX_ACTIVE_PER_USER} transfers in progress; wait for one to finish")
            now = self._clock()
            rec = {"id": f"xfer_{uuid.uuid4().hex[:16]}", "user_id": user_id, "from_device": SERVER, "to_device": to_device,
                   "from_name": "the server", "to_name": getattr(dst, "name", "destination"), "path": art.name,
                   "dest_path": dest_path, "status": "ready", "filename": art.name, "size": art.size, "sha256": art.sha256,
                   "received": art.size, "saved_as": None, "error": None, "created_at": now, "updated_at": now,
                   "started_at": now, "finished_at": None, "down_sent": 0, "speed": None, "_win": None, "_pushed_at": None}
            self._t[rec["id"]] = rec
            self._open_trace(rec, "server_to_device")
        try:
            await asyncio.to_thread(shutil.copyfile, art.path, self._blob(rec["id"]))   # the artifact stays for its TTL
            os.chmod(self._blob(rec["id"]), 0o600)
            await self._devices.send(to_device, {
                "type": "transfer.download", "transfer_id": rec["id"], "filename": art.name, "size": art.size,
                "sha256": art.sha256, "dest_path": dest_path, "max_bytes": self._max})
        except Exception as exc:
            await self._finish(rec, "failed", f"could not reach {rec['to_name']}: {exc}", notify=False)
            raise TransferError(f"could not reach {rec['to_name']}", 409) from exc
        await self._push(rec, force=True)
        return self.view(rec)

    # ---- source device
    def _role(self, rec: Dict[str, Any], device_id: Optional[str], role: str) -> None:
        want = rec["from_device"] if role == "source" else rec["to_device"]
        if device_id != want:
            raise TransferError("this transfer is not for this device", 403)

    @_traced("transfer.begin")
    async def begin(self, user_id: str, device_id: Optional[str], tid: str, *, size: int, sha256: str, filename: str) -> Dict[str, Any]:
        rec = self._own(user_id, tid)
        self._role(rec, device_id, "source")
        if rec["status"] not in ("requested", "uploading"):
            raise TransferError(f"transfer is {rec['status']}", 409)
        if not isinstance(size, int) or size < 0 or size > self._max:
            await self._finish(rec, "failed", f"the file is larger than the {human_size(self._max)} limit")
            raise TransferError(f"the file is larger than the {human_size(self._max)} limit", 413)
        if not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
            raise TransferError("bad sha256")
        if rec["status"] == "uploading" and (rec["size"], rec["sha256"]) != (size, sha256):
            raise TransferError("the file changed while it was being sent", 409)
        rec.update(size=size, sha256=sha256, filename=clean_filename(filename), status="uploading", updated_at=self._clock())
        blob = self._blob(tid)
        if not blob.exists():
            fd = os.open(blob, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        rec["received"] = blob.stat().st_size
        self._tick(rec, "up", rec["received"])
        await self._push(rec, force=True)
        return self.view(rec)

    async def put_chunk(self, user_id: str, device_id: Optional[str], tid: str, offset: int, data: bytes) -> int:
        rec = self._own(user_id, tid)
        self._role(rec, device_id, "source")
        if rec["status"] != "uploading":
            raise TransferError(f"transfer is {rec['status']}", 409)
        if len(data) > MAX_CHUNK:
            raise TransferError("chunk too large", 413)
        blob = self._blob(tid)
        have = blob.stat().st_size if blob.exists() else 0
        if offset != have:
            raise TransferError(f"expected offset {have}", 409)          # the device asks GET /transfers/{id} and resumes
        if have + len(data) > rec["size"]:
            raise TransferError("more data than the declared size", 413)
        with open(blob, "ab") as f:
            f.write(data)
        rec["received"] = have + len(data)
        rec["_chunks"] = rec.get("_chunks", 0) + 1            # counted, not traced one by one (thousands per file)
        rec["updated_at"] = self._clock()
        self._tick(rec, "up", rec["received"])
        await self._push(rec)
        return rec["received"]

    @_traced("transfer.finish_upload")
    async def finish_upload(self, user_id: str, device_id: Optional[str], tid: str) -> Dict[str, Any]:
        rec = self._own(user_id, tid)
        self._role(rec, device_id, "source")
        if rec["status"] != "uploading":
            raise TransferError(f"transfer is {rec['status']}", 409)
        blob = self._blob(tid)
        if (blob.stat().st_size if blob.exists() else 0) != rec["size"]:
            raise TransferError("the upload is incomplete", 409)
        digest = await asyncio.to_thread(_sha256_file, blob)
        if digest != rec["sha256"]:
            await self._finish(rec, "failed", "the uploaded data does not match its checksum")
            raise TransferError("checksum mismatch", 422)
        if rec["to_device"] == SERVER:
            # The relay copy becomes a server-held file for tasks; there is no second leg.
            from pai.transfer.artifacts import ArtifactError
            try:
                art = self._artifacts.add(user_id, blob, name=rec["filename"], sha256=rec["sha256"], size=rec["size"],
                                       origin={"capability": "transfer.stage", "from_device": rec.get("from_device"), "transfer_id": rec.get("id")})
            except ArtifactError as exc:
                await self._finish(rec, "failed", str(exc), notify=False)
                raise TransferError(str(exc), 409) from exc
            rec["saved_as"] = art.id
            await self._finish(rec, "done", None, notify=False)
            return self.view(rec)
        rec.update(status="ready", updated_at=self._clock(), speed=None, _win=None)
        await self._push(rec, force=True)
        try:
            await self._devices.send(rec["to_device"], {
                "type": "transfer.download", "transfer_id": tid, "filename": rec["filename"], "size": rec["size"],
                "sha256": rec["sha256"], "dest_path": rec["dest_path"], "max_bytes": self._max})
        except Exception as exc:
            await self._finish(rec, "failed", f"could not reach {rec['to_name']}: {exc}")
            raise TransferError(f"could not reach {rec['to_name']}", 409) from exc
        return self.view(rec)

    # ---- destination device
    def open_download(self, user_id: str, device_id: Optional[str], tid: str) -> Tuple[Path, int]:
        rec = self._own(user_id, tid)
        self._role(rec, device_id, "destination")
        if rec["status"] not in ("ready", "downloading"):
            raise TransferError(f"transfer is {rec['status']}", 409)
        if rec["status"] != "downloading":
            rec.update(down_sent=0, speed=None, _win=None)
            rec["_force_push"] = True
        rec.update(status="downloading", updated_at=self._clock())
        blob = self._blob(tid)
        if not blob.exists():
            raise TransferError("the file is no longer available", 410)
        return blob, rec["size"]

    @_traced("transfer.complete")
    async def complete(self, user_id: str, device_id: Optional[str], tid: str, saved_as: Optional[str]) -> Dict[str, Any]:
        rec = self._own(user_id, tid)
        self._role(rec, device_id, "destination")
        if rec["status"] not in ("ready", "downloading"):
            raise TransferError(f"transfer is {rec['status']}", 409)
        rec["saved_as"] = (saved_as or "")[:500] or None
        await self._finish(rec, "done", None)
        return self.view(rec)

    @_traced("transfer.fail")
    async def fail(self, user_id: str, device_id: Optional[str], tid: str, reason: str) -> Dict[str, Any]:
        rec = self._own(user_id, tid)
        if device_id not in (rec["from_device"], rec["to_device"]):
            raise TransferError("this transfer is not for this device", 403)
        if rec["status"] in DONE:
            return self.view(rec)
        await self._finish(rec, "failed", (reason or "the device reported a failure")[:300])
        return self.view(rec)

    @_traced("transfer.cancel")
    async def cancel(self, user_id: str, tid: str) -> Dict[str, Any]:
        rec = self._own(user_id, tid)
        if rec["status"] in ACTIVE:
            await self._finish(rec, "cancelled", None, notify=False)
        return self.view(rec)

    # ------------------------------------------------------------------ housekeeping
    async def _finish(self, rec: Dict[str, Any], status: str, error: Optional[str], *, notify: bool = True) -> None:
        rec.update(status=status, error=error, updated_at=self._clock(), finished_at=self._clock())
        rec["_closing"] = {"error": error, "status": {"done": "completed", "cancelled": "cancelled"}.get(status, "failed"),
                           "transfer_status": status}
        if not rec.get("_in_span"):                    # inside a command's span the trace is closed after the span ends
            self._close_trace(rec)
        await self._push(rec, force=True)
        try:
            self._blob(rec["id"]).unlink(missing_ok=True)                # the relay copy never outlives the transfer
        except OSError as exc:
            logger.warning("transfer {}: could not delete its blob: {}", rec["id"], exc)
        if notify and self._notifier is not None and status in ("done", "failed", "expired"):
            title = {"done": f"📁 {rec.get('filename')} arrived", "failed": f"⚠️ {rec.get('filename') or 'file'} was not sent",
                     "expired": "File transfer expired"}[status]
            try:
                await self._notifier.notify(rec["user_id"], title, self.summary(rec),
                                            {"type": "transfer", "transfer_id": rec["id"], "status": status})
            except Exception as exc:
                logger.warning("transfer notification failed: {}", exc)
        self._trim(rec["user_id"])

    def _trim(self, user_id: str) -> None:
        done = sorted((r for r in self._t.values() if r["user_id"] == user_id and r["status"] in DONE),
                      key=lambda r: r["updated_at"], reverse=True)
        for r in done[KEEP_FINISHED_PER_USER:]:
            self._t.pop(r["id"], None)

    async def sweep(self) -> None:
        now = self._clock()
        for rec in list(self._t.values()):
            if rec["status"] not in ACTIVE:
                continue
            idle = now - rec["updated_at"]
            if rec["status"] == "ready" and idle > READY_TTL:
                await self._finish(rec, "expired", f"{rec['to_name']} did not pick it up in time")
            elif rec["status"] in ("requested", "uploading", "downloading") and idle > IDLE_TTL:
                await self._finish(rec, "failed", "no progress for 15 minutes")
