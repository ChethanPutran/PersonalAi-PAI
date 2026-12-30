"""The transfer broker: one record per transfer, a private blob file while it is in flight."""

from __future__ import annotations

import asyncio
import builtins
import functools
import hashlib
import inspect
import os
import re
import shutil
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast

from loguru import logger

from pai.files.placer import PathPlacementError, PathPlacer, place_path
from pai_trace.tracer import get_tracer, lifecycle_trace_id

MAX_BYTES = 1024**3  # 1 GiB per file
MAX_CHUNK = 16 * 1024 * 1024  # one PUT
MAX_ACTIVE_PER_USER = 5
SERVER = "server"  # destination of a transfer that ends in the ArtifactStore
KEEP_FINISHED_PER_USER = 50
READY_TTL = timedelta(minutes=30)  # uploaded but not picked up
IDLE_TTL = timedelta(minutes=15)  # no progress while uploading / downloading
PAUSED_TTL = timedelta(hours=2)  # paused this long: the relay copy is dropped and the transfer expires
ID_RE = re.compile(r"^xfer_[0-9a-f]{16}$")

PAUSED = "paused"
ACTIVE = ("requested", "uploading", "ready", "downloading", PAUSED)
# Where a resumed transfer goes back to: the leg it was on (a download restarts from "ready", the device asks for a
# Range from what it already has).
RESUME_TO = {"requested": "requested", "uploading": "uploading", "ready": "ready", "downloading": "ready"}
DONE = ("done", "failed", "cancelled", "expired")
# A device that understands the `transfer.pause` frame says so at registration (`metadata.features`). One that does
# not (an older app or pai-device) treats the 409 a paused transfer answers as a failure, so pausing it is refused.
PAUSE_FEATURE = "transfer.pause"


def device_features(device: object) -> list[str]:
    """The features a device reported at registration (`metadata.features`); empty when it reported none."""
    meta = getattr(device, "metadata", None)
    features = meta.get("features") if isinstance(meta, dict) else None
    return [str(f) for f in features] if isinstance(features, list) else []


def utcnow() -> datetime:
    return datetime.now(UTC)


class TransferError(Exception):
    """A refusal with a plain-words message and an HTTP-ish status for the route."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class Notifier(Protocol):
    async def notify(self, user_id: str, title: str, body: str, data: dict[str, Any]) -> None: ...


def clean_filename(name: str) -> str:
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = "".join(ch for ch in base if ch.isprintable() and ch not in '<>:"|?*')[:200].strip(". ")
    return base or "file"


BYTES_PER_UNIT = 1024
SHORT_DURATION_SECONDS = 90  # below this a duration is shown in seconds
LONG_DURATION_SECONDS = 5400  # at or above this a duration is shown in hours
MINUTES_ONLY_SECONDS = 600  # between the two, minutes are shown with seconds below this
MIN_RATE_WINDOW_SECONDS = 0.5  # shortest window used for a first speed estimate

_TracedFn = TypeVar("_TracedFn", bound=Callable[..., Awaitable[Any]])


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < BYTES_PER_UNIT or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= BYTES_PER_UNIT
    return f"{n} B"


def human_rate(bps: float) -> str:
    return f"{human_size(int(bps))}/s"


def human_duration(seconds: float) -> str:
    s = int(max(seconds, 0))
    if s < SHORT_DURATION_SECONDS:
        return f"{s} s"
    if s < LONG_DURATION_SECONDS:
        return f"{s // 60} min {s % 60:02d} s" if s < MINUTES_ONLY_SECONDS else f"{s // 60} min"
    return f"{s // 3600} h {(s % 3600) // 60} min"


PUSH_EVERY_SECONDS = 1.0  # live progress frames per transfer, at most
RATE_WINDOW_SECONDS = 2.0


def _append_private(path: Path, data: bytes) -> None:
    """Append ``data`` to a relay copy, creating it owner-only (0600) so it is never readable by others, even briefly."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "ab") as f:
        f.write(data)


def _copy_private(src: Path | str, dst: Path) -> None:
    """Copy a file to ``dst`` created owner-only (0600) from the first byte."""
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(src, "rb") as source, os.fdopen(fd, "wb") as target:
        shutil.copyfileobj(source, target)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _traced(name: str) -> Callable[[_TracedFn], _TracedFn]:
    """Run a transfer command as a span of that transfer's own trace (no-op when the transfer is unknown)."""

    def deco(fn: _TracedFn) -> _TracedFn:
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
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

        return cast(_TracedFn, wrapper)

    return deco


class TransferService:
    @property
    def artifacts(self) -> Any:
        """The ArtifactStore (files the server holds for tasks), or None."""
        return self._artifacts

    def __init__(
        self,
        *,
        directory: Path,
        devices: Any,
        notifier: Notifier | None = None,
        clock: Callable[[], datetime] = utcnow,
        max_bytes: int = MAX_BYTES,
        has_files_plugin: Callable[[str], Awaitable[bool]] | None = None,
        path_placer: PathPlacer | None = None,
        artifacts: Any = None,
    ) -> None:
        self._dir = Path(directory)
        self._artifacts = artifacts  # ArtifactStore: where a transfer TO THE SERVER ends (create_to_server)
        # device id -> is the Files plugin installed there? None = not checked here (the devices still check).
        self._has_files_plugin = has_files_plugin
        self._path_placer = path_placer
        self._devices = devices  # DeviceManager: get, is_connected, send, list_devices
        self._notifier = notifier
        self._clock = clock
        self._max = max_bytes
        self._t: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._loop_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for f in self._dir.glob("xfer_*.part"):  # left over from before a restart: nobody can resume these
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
            except Exception:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                logger.exception("transfer sweep failed")

    # ------------------------------------------------------------------ views
    def _blob(self, tid: str) -> Path:
        if not ID_RE.match(tid):
            raise TransferError("transfer not found", 404)
        return self._dir / f"{tid}.part"

    def timing(self, rec: dict[str, Any]) -> dict[str, Any]:
        """Live numbers: how far, how fast, how long so far, how long to go."""
        now = self._clock()
        size, received, down = rec.get("size"), rec["received"], rec["down_sent"]
        status, speed = rec["status"], rec.get("speed")
        end = rec.get("finished_at") or now
        elapsed = max((end - rec["started_at"]).total_seconds(), 0.0)
        percent: float | None = None
        if status == "done":
            percent = 100.0
        elif size:
            percent = round(min(99.9, (received + down) * 100 / (2 * size)), 1)  # half the work is each leg
        eta: float | None = None
        if status in ("uploading", "downloading") and size and speed and speed > 0:
            remaining = (size - received) + size if status == "uploading" else size - down
            eta = round(max(remaining, 0) / speed)
        return {
            "percent": percent,
            "speed_bps": round(speed) if speed and status in ("uploading", "downloading") else None,
            "eta_seconds": eta,
            "elapsed_seconds": round(elapsed, 1),
            "uploaded": received,
            "downloaded": down,
            "started_at": rec["started_at"].isoformat(),
            "finished_at": rec["finished_at"].isoformat() if rec.get("finished_at") else None,
        }

    def view(self, rec: dict[str, Any]) -> dict[str, Any]:
        return {
            k: rec[k]
            for k in (
                "id",
                "status",
                "from_device",
                "to_device",
                "from_name",
                "to_name",
                "path",
                "filename",
                "size",
                "received",
                "saved_as",
                "error",
            )
        } | {"created_at": rec["created_at"].isoformat(), **self.timing(rec), "summary": self.summary(rec)}

    def summary(self, rec: dict[str, Any]) -> str:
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
            return f"{name} ({human_size(size or 0)}) arrived on {rec['to_name']} in {human_duration(took)}{avg}" + (
                f" as {rec['saved_as']}" if rec.get("saved_as") else ""
            )
        if s == PAUSED:
            done = f" at {t['percent']:.0f}%" if t["percent"] is not None else ""
            return f"{name}: paused{done} ({route})"
        if s == "failed":
            return f"{name}: failed ({rec.get('error') or 'unknown reason'})"
        return f"{name}: {s}"

    def _tick(self, rec: dict[str, Any], phase: str, done: int) -> None:
        """Keep a rolling transfer speed (bytes/s over the last couple of seconds of THIS leg)."""
        now = self._clock()
        w = rec.get("_win")
        if w is None or w[0] != phase:
            rec["_win"], rec["speed"] = (phase, now, done), None
            return
        _, t0, b0 = w
        dt = (now - t0).total_seconds()
        if dt >= RATE_WINDOW_SECONDS or (rec.get("speed") is None and dt >= MIN_RATE_WINDOW_SECONDS and done > b0):
            rec["speed"] = max(done - b0, 0) / dt
            if dt >= RATE_WINDOW_SECONDS:
                rec["_win"] = (phase, now, done)

    async def _push(self, rec: dict[str, Any], *, force: bool = False) -> None:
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
        except Exception as exc:  # one dead socket must not stop the transfer  # noqa: BLE001 - boundary, handled below
            logger.debug("transfer progress push failed: {}", exc)

    def is_paused(self, tid: str) -> bool:
        """True while the owner has this transfer paused (the download stream stops at its next block)."""
        rec = self._t.get(tid)
        return rec is not None and rec["status"] == PAUSED

    async def note_download(self, tid: str, sent: int) -> None:
        """The destination has been sent ``sent`` bytes so far (called as the download streams)."""
        rec = self._t.get(tid)
        if rec is None:
            return
        rec["down_sent"] = sent
        rec["updated_at"] = self._clock()
        self._tick(rec, "down", sent)
        await self._push(rec)

    def _open_trace(self, rec: dict[str, Any], route: str) -> None:
        """One trace per transfer, across every request the two devices and the app make about it."""
        rec["_trace_at"] = get_tracer().open_lifecycle(
            lifecycle_trace_id("transfer", rec["id"]),
            "transfer.run",
            {
                "user_id": rec["user_id"],
                "transfer_id": rec["id"],
                "from_device_id": rec["from_device"],
                "to_device_id": rec["to_device"],
                "route": route,
            },
        )

    def _close_trace(self, rec: dict[str, Any]) -> None:
        closing = rec.pop("_closing", None)
        if closing is None:
            return
        get_tracer().close_lifecycle(
            lifecycle_trace_id("transfer", rec["id"]),
            "transfer.run",
            started_at=rec.get("_trace_at"),
            error=closing["error"],
            status=closing["status"],
            attributes={
                "transfer_status": closing["transfer_status"],
                "size_bytes": rec.get("size"),
                "received_bytes": rec.get("received"),
                "chunk_count": rec.get("_chunks", 0),
            },
        )

    def _own(self, user_id: str, tid: str) -> dict[str, Any]:
        rec = self._t.get(tid)
        if rec is None or rec["user_id"] != user_id:
            raise TransferError("transfer not found", 404)  # same answer for "missing" and "not yours"
        return rec

    def list(self, user_id: str) -> builtins.list[dict[str, Any]]:
        rows = sorted(
            (r for r in self._t.values() if r["user_id"] == user_id), key=lambda r: r["created_at"], reverse=True
        )
        return [self.view(r) for r in rows]

    def get(self, user_id: str, tid: str) -> dict[str, Any]:
        return self.view(self._own(user_id, tid))

    # ------------------------------------------------------------------ commands
    async def _device(self, user_id: str, device_id: str, what: str) -> Any:
        d = await self._devices.get(device_id)
        if d is None or getattr(d, "user_id", None) != user_id:
            raise TransferError(f"{what} device not found", 404)
        return d

    async def _not_ready(
        self, user_id: str, devices: Sequence[Any], source_device_id: str | None
    ) -> tuple[TransferError, ...]:
        """Everything that keeps these devices from taking part, the most basic first; empty = they can."""
        from pai.security.remote_access import remote_access_denial

        denied, offline, no_files = [], [], []
        for dev in devices:
            name = getattr(dev, "name", None) or "the device"
            denial = await remote_access_denial(
                self._devices,
                user_id=user_id,
                target_device_id=dev.id,
                source_device_id=source_device_id,
                kind="invoke",
            )
            if denial is not None:
                denied.append(TransferError(denial.message, 403))
            if not await self._devices.is_connected(dev.id):
                offline.append(
                    TransferError(f"{name} is offline: open PAI there. A device must be online for a transfer.", 409)
                )
            if self._has_files_plugin is not None and not await self._has_files_plugin(dev.id):
                no_files.append(
                    TransferError(
                        f"{name} does not have the Files plugin, which file sharing needs. "
                        "Install and enable it there first (Plugins > Files).",
                        409,
                    )
                )
        return (*denied, *offline, *no_files)

    async def missing_for(
        self, user_id: str, *, from_device: str, to_device: str, source_device_id: str | None
    ) -> tuple[str, ...]:
        """What must be fixed on the devices before this transfer could start, in words (nothing is created)."""
        ids = [i for i in (from_device, to_device) if i != SERVER]
        devices = [await self._device(user_id, i, "transfer") for i in ids]
        return tuple(str(problem) for problem in await self._not_ready(user_id, devices, source_device_id))

    async def create(
        self,
        user_id: str,
        *,
        from_device: str,
        to_device: str,
        path: str,
        dest_path: str | None = None,
        source_device_id: str | None = None,
    ) -> dict[str, Any]:
        if from_device == SERVER:
            return await self._create_from_server(
                user_id, art_id=path, to_device=to_device, dest_path=dest_path, source_device_id=source_device_id
            )
        to_server = to_device == SERVER
        if to_server and (self._artifacts is None or dest_path):
            raise TransferError("this server cannot hold files for tasks", 409)
        if from_device == to_device:
            raise TransferError("pick two different devices")
        if not path or "\x00" in path or ".." in path.replace("\\", "/").split("/"):
            raise TransferError("the path must be absolute (or start with ~) and must not contain '..'")
        if dest_path and ("\x00" in dest_path or ".." in dest_path.replace("\\", "/").split("/")):
            raise TransferError("the destination path must not contain '..'")
        src = await self._device(user_id, from_device, "source")
        dst = None if to_server else await self._device(user_id, to_device, "destination")
        # A folder name ("Downloads/report.pdf") becomes the real path on the device that holds it. Done after the
        # ownership lookups so a problem never describes someone else's device (design PAI-PLG-015, 5.6).
        try:
            path = await place_path(self._path_placer, from_device, path)
            if dest_path and dst is not None:
                dest_path = await place_path(self._path_placer, to_device, dest_path, lenient=True)
        except PathPlacementError as exc:
            raise TransferError(exc.problem.message) from exc
        if not path.startswith(("/", "~")):
            raise TransferError("the path must be absolute (or start with ~) and must not contain '..'")
        # Reading on one device and writing on another is acting on both: each needs its own owner's opt-in
        # unless the request comes from that very device.
        problems = await self._not_ready(user_id, [src] if dst is None else [src, dst], source_device_id)
        if problems:
            raise problems[0]
        async with self._lock:
            if (
                sum(1 for r in self._t.values() if r["user_id"] == user_id and r["status"] in ACTIVE)
                >= MAX_ACTIVE_PER_USER
            ):
                raise TransferError(
                    f"you already have {MAX_ACTIVE_PER_USER} transfers in progress; wait for one to finish"
                )
            now = self._clock()
            rec = {
                "id": f"xfer_{uuid.uuid4().hex[:16]}",
                "user_id": user_id,
                "from_device": from_device,
                "to_device": to_device,
                "from_name": getattr(src, "name", "source"),
                "to_name": "the server" if to_server else getattr(dst, "name", "destination"),
                "path": path,
                "dest_path": dest_path,
                "status": "requested",
                "filename": None,
                "size": None,
                "sha256": None,
                "received": 0,
                "saved_as": None,
                "error": None,
                "created_at": now,
                "updated_at": now,
                "started_at": now,
                "finished_at": None,
                "down_sent": 0,
                "speed": None,
                "_win": None,
                "_pushed_at": None,
            }
            self._t[rec["id"]] = rec
            self._open_trace(rec, "device_to_server" if to_server else "device_to_device")
        try:
            await self._devices.send(
                from_device, {"type": "transfer.upload", "transfer_id": rec["id"], "path": path, "max_bytes": self._max}
            )
        except Exception as exc:
            await self._finish(rec, "failed", f"could not reach {rec['from_name']}: {exc}", notify=False)
            raise TransferError(f"could not reach {rec['from_name']}", 409) from exc
        return self.view(rec)

    async def _create_from_server(
        self, user_id: str, *, art_id: str, to_device: str, dest_path: str | None, source_device_id: str | None
    ) -> dict[str, Any]:
        """A file the server holds (an ArtifactStore entry) goes to one of the user's devices: only the download leg."""
        from pai.transfer.artifacts import ArtifactError

        if self._artifacts is None:
            raise TransferError("this server cannot hold files for tasks", 409)
        if to_device == SERVER:
            raise TransferError("pick two different devices")
        if dest_path and ("\x00" in dest_path or ".." in dest_path.replace("\\", "/").split("/")):
            raise TransferError("the destination path must not contain '..'")
        try:
            art = self._artifacts.get(user_id, art_id)  # owner checked: someone else's id is "not found"
        except ArtifactError as exc:
            raise TransferError(str(exc), 404) from exc
        dst = await self._device(user_id, to_device, "destination")
        problems = await self._not_ready(user_id, [dst], source_device_id)
        if problems:
            raise problems[0]
        async with self._lock:
            if (
                sum(1 for r in self._t.values() if r["user_id"] == user_id and r["status"] in ACTIVE)
                >= MAX_ACTIVE_PER_USER
            ):
                raise TransferError(
                    f"you already have {MAX_ACTIVE_PER_USER} transfers in progress; wait for one to finish"
                )
            now = self._clock()
            rec = {
                "id": f"xfer_{uuid.uuid4().hex[:16]}",
                "user_id": user_id,
                "from_device": SERVER,
                "to_device": to_device,
                "from_name": "the server",
                "to_name": getattr(dst, "name", "destination"),
                "path": art.name,
                "dest_path": dest_path,
                "status": "ready",
                "filename": art.name,
                "size": art.size,
                "sha256": art.sha256,
                "received": art.size,
                "saved_as": None,
                "error": None,
                "created_at": now,
                "updated_at": now,
                "started_at": now,
                "finished_at": None,
                "down_sent": 0,
                "speed": None,
                "_win": None,
                "_pushed_at": None,
            }
            self._t[rec["id"]] = rec
            self._open_trace(rec, "server_to_device")
        try:
            # The artifact stays for its TTL; the relay copy is created owner-only from the start (no chmod window).
            await asyncio.to_thread(_copy_private, art.path, self._blob(rec["id"]))
            await self._devices.send(
                to_device,
                {
                    "type": "transfer.download",
                    "transfer_id": rec["id"],
                    "filename": art.name,
                    "size": art.size,
                    "sha256": art.sha256,
                    "dest_path": dest_path,
                    "max_bytes": self._max,
                },
            )
        except Exception as exc:
            await self._finish(rec, "failed", f"could not reach {rec['to_name']}: {exc}", notify=False)
            raise TransferError(f"could not reach {rec['to_name']}", 409) from exc
        await self._push(rec, force=True)
        return self.view(rec)

    # ---- source device
    def _role(self, rec: dict[str, Any], device_id: str | None, role: str) -> None:
        want = rec["from_device"] if role == "source" else rec["to_device"]
        if device_id != want:
            raise TransferError("this transfer is not for this device", 403)

    @_traced("transfer.begin")
    async def begin(
        self, user_id: str, device_id: str | None, tid: str, *, size: int, sha256: str, filename: str
    ) -> dict[str, Any]:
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
        rec.update(
            size=size, sha256=sha256, filename=clean_filename(filename), status="uploading", updated_at=self._clock()
        )
        blob = self._blob(tid)
        if not blob.exists():
            fd = os.open(blob, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        rec["received"] = blob.stat().st_size
        self._tick(rec, "up", rec["received"])
        await self._push(rec, force=True)
        return self.view(rec)

    async def put_chunk(self, user_id: str, device_id: str | None, tid: str, offset: int, data: bytes) -> int:
        rec = self._own(user_id, tid)
        self._role(rec, device_id, "source")
        if rec["status"] != "uploading":
            raise TransferError(f"transfer is {rec['status']}", 409)
        if len(data) > MAX_CHUNK:
            raise TransferError("chunk too large", 413)
        blob = self._blob(tid)
        have = blob.stat().st_size if blob.exists() else 0
        if offset != have:
            raise TransferError(f"expected offset {have}", 409)  # the device asks GET /transfers/{id} and resumes
        if have + len(data) > rec["size"]:
            raise TransferError("more data than the declared size", 413)
        if rec.get("_writing"):  # the write below awaits: a second chunk for the same offset must not interleave
            raise TransferError("a chunk is already being written", 409)
        rec["_writing"] = True
        try:
            await asyncio.to_thread(_append_private, blob, data)  # up to 16 MiB: never on the event loop
        finally:
            rec["_writing"] = False
        rec["received"] = have + len(data)
        rec["_chunks"] = rec.get("_chunks", 0) + 1  # counted, not traced one by one (thousands per file)
        rec["updated_at"] = self._clock()
        self._tick(rec, "up", rec["received"])
        await self._push(rec)
        return int(rec["received"])

    @_traced("transfer.finish_upload")
    async def finish_upload(self, user_id: str, device_id: str | None, tid: str) -> dict[str, Any]:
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
                art = self._artifacts.add(
                    user_id,
                    blob,
                    name=rec["filename"],
                    sha256=rec["sha256"],
                    size=rec["size"],
                    origin={
                        "capability": "transfer.stage",
                        "from_device": rec.get("from_device"),
                        "transfer_id": rec.get("id"),
                    },
                )
            except ArtifactError as exc:
                await self._finish(rec, "failed", str(exc), notify=False)
                raise TransferError(str(exc), 409) from exc
            rec["saved_as"] = art.id
            await self._finish(rec, "done", None, notify=False)
            return self.view(rec)
        rec.update(status="ready", updated_at=self._clock(), speed=None, _win=None)
        await self._push(rec, force=True)
        try:
            await self._devices.send(rec["to_device"], self._download_frame(rec))
        except Exception as exc:
            await self._finish(rec, "failed", f"could not reach {rec['to_name']}: {exc}")
            raise TransferError(f"could not reach {rec['to_name']}", 409) from exc
        return self.view(rec)

    def _download_frame(self, rec: dict[str, Any]) -> dict[str, Any]:
        """What tells the destination to fetch the file (again, after a pause: it resumes from its partial copy)."""
        return {
            "type": "transfer.download",
            "transfer_id": rec["id"],
            "filename": rec["filename"],
            "size": rec["size"],
            "sha256": rec["sha256"],
            "dest_path": rec["dest_path"],
            "max_bytes": self._max,
        }

    # ---- destination device
    def open_download(self, user_id: str, device_id: str | None, tid: str) -> tuple[Path, int]:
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
    async def complete(self, user_id: str, device_id: str | None, tid: str, saved_as: str | None) -> dict[str, Any]:
        rec = self._own(user_id, tid)
        self._role(rec, device_id, "destination")
        # A download that ended just as the user paused it still counts: the file is already in place.
        finishing = rec["status"] == PAUSED and rec.get("_resume_from") in ("ready", "downloading")
        if rec["status"] not in ("ready", "downloading") and not finishing:
            raise TransferError(f"transfer is {rec['status']}", 409)
        rec["saved_as"] = (saved_as or "")[:500] or None
        await self._finish(rec, "done", None)
        return self.view(rec)

    @_traced("transfer.fail")
    async def fail(self, user_id: str, device_id: str | None, tid: str, reason: str) -> dict[str, Any]:
        rec = self._own(user_id, tid)
        if device_id not in (rec["from_device"], rec["to_device"]):
            raise TransferError("this transfer is not for this device", 403)
        if rec["status"] in DONE:
            return self.view(rec)
        await self._finish(rec, "failed", (reason or "the device reported a failure")[:300])
        return self.view(rec)

    @_traced("transfer.pause")
    async def pause(self, user_id: str, tid: str) -> dict[str, Any]:
        """Stop moving bytes but keep what arrived: the relay copy and the destination's partial copy stay.

        Both devices are told (``transfer.pause``) so they stop between chunks without reporting a failure; a chunk
        or download asked for while paused is refused (409) so a device that missed the frame stops too."""
        rec = self._own(user_id, tid)
        if rec["status"] == PAUSED:
            return self.view(rec)
        if rec["status"] not in ACTIVE:
            raise TransferError(f"transfer is {rec['status']}", 409)
        await self._check_can_pause(rec)
        rec.update(_resume_from=rec["status"], status=PAUSED, updated_at=self._clock(), speed=None, _win=None)
        frame = {"type": "transfer.pause", "transfer_id": tid}
        for dev in (rec["from_device"], rec["to_device"]):
            if dev == SERVER:
                continue
            try:
                await self._devices.send(dev, frame)
            except Exception as exc:  # noqa: BLE001 - an offline device stops anyway: the server refuses its chunks
                logger.debug("transfer {}: pause frame to {} not delivered: {}", tid, dev, exc)
        await self._push(rec, force=True)
        return self.view(rec)

    async def _check_can_pause(self, rec: dict[str, Any]) -> None:
        """Refuse (409) when the device moving the bytes now is too old to know the pause frame: it would take the
        server's "paused" answer for a failure and fail the whole transfer."""
        upload_leg = rec["status"] in ("requested", "uploading")
        dev = rec["from_device"] if upload_leg else rec["to_device"]
        if dev == SERVER:
            return
        device = await self._devices.get(dev)
        if device is not None and PAUSE_FEATURE in device_features(device):
            return
        name = (rec["from_name"] if upload_leg else rec["to_name"]) or "This device"
        raise TransferError(f"{name} needs an update to pause transfers", 409)

    @_traced("transfer.resume")
    async def resume(self, user_id: str, tid: str) -> dict[str, Any]:
        """Continue a paused transfer from where it stopped: the device of the current leg is asked again and
        resumes from the bytes already held (the server's for an upload, its own partial copy for a download)."""
        rec = self._own(user_id, tid)
        if rec["status"] != PAUSED:
            if rec["status"] in ACTIVE:
                return self.view(rec)
            raise TransferError(f"transfer is {rec['status']}", 409)
        back = RESUME_TO.get(rec.get("_resume_from") or "", "requested")
        upload_leg = back in ("requested", "uploading")
        device = rec["from_device"] if upload_leg else rec["to_device"]
        if not await self._devices.is_connected(device):
            name = rec["from_name"] if upload_leg else rec["to_name"]
            raise TransferError(f"{name} is offline: it must be online to continue", 409)
        rec.update(status=back, updated_at=self._clock(), speed=None, _win=None)
        rec.pop("_resume_from", None)
        frame = (
            {"type": "transfer.upload", "transfer_id": tid, "path": rec["path"], "max_bytes": self._max}
            if upload_leg
            else self._download_frame(rec)
        )
        try:
            await self._devices.send(device, frame)
        except Exception as exc:
            rec.update(_resume_from=back, status=PAUSED)
            raise TransferError("could not reach the device; it is still paused", 409) from exc
        await self._push(rec, force=True)
        return self.view(rec)

    @_traced("transfer.cancel")
    async def cancel(self, user_id: str, tid: str) -> dict[str, Any]:
        rec = self._own(user_id, tid)
        if rec["status"] in ACTIVE:
            await self._finish(rec, "cancelled", None, notify=False)
        return self.view(rec)

    # ------------------------------------------------------------------ housekeeping
    async def _finish(self, rec: dict[str, Any], status: str, error: str | None, *, notify: bool = True) -> None:
        rec.update(status=status, error=error, updated_at=self._clock(), finished_at=self._clock())
        rec["_closing"] = {
            "error": error,
            "status": {"done": "completed", "cancelled": "cancelled"}.get(status, "failed"),
            "transfer_status": status,
        }
        if not rec.get("_in_span"):  # inside a command's span the trace is closed after the span ends
            self._close_trace(rec)
        await self._push(rec, force=True)
        try:
            self._blob(rec["id"]).unlink(missing_ok=True)  # the relay copy never outlives the transfer
        except OSError as exc:
            logger.warning("transfer {}: could not delete its blob: {}", rec["id"], exc)
        if notify and self._notifier is not None and status in ("done", "failed", "expired"):
            title = {
                "done": f"📁 {rec.get('filename')} arrived",
                "failed": f"⚠️ {rec.get('filename') or 'file'} was not sent",
                "expired": "File transfer expired",
            }[status]
            try:
                await self._notifier.notify(
                    rec["user_id"],
                    title,
                    self.summary(rec),
                    {"type": "transfer", "transfer_id": rec["id"], "status": status},
                )
            except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                logger.warning("transfer notification failed: {}", exc)
        self._trim(rec["user_id"])

    def _trim(self, user_id: str) -> None:
        done = sorted(
            (r for r in self._t.values() if r["user_id"] == user_id and r["status"] in DONE),
            key=lambda r: r["updated_at"],
            reverse=True,
        )
        for r in done[KEEP_FINISHED_PER_USER:]:
            self._t.pop(r["id"], None)

    async def sweep(self) -> None:
        now = self._clock()
        for rec in list(self._t.values()):
            if rec["status"] not in ACTIVE:
                continue
            idle = now - rec["updated_at"]
            if rec["status"] == PAUSED:
                if idle > PAUSED_TTL:
                    await self._finish(rec, "expired", "it was paused for too long")
                continue
            if rec["status"] == "ready" and idle > READY_TTL:
                await self._finish(rec, "expired", f"{rec['to_name']} did not pick it up in time")
            elif rec["status"] in ("requested", "uploading", "downloading") and idle > IDLE_TTL:
                await self._finish(rec, "failed", "no progress for 15 minutes")
