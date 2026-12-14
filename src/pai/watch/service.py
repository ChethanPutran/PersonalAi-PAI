"""The watch service: keeps watches, hands them to the device that runs them, turns its reports into events.

State machine (``apply_report``) is a pure function so it can be tested without a database or a device.

    device report (every interval)     ->  sample saved (answers "how is it going?")
    finished / error                   ->  terminal: status finished|error, user notified, watch removed from the device
    ok -> stalled                      ->  user notified once; stalled -> ok is recorded quietly
    device silent for > grace seconds  ->  "lost" (the device went offline), notified once
    older than expires_after_hours     ->  expired, user told
"""

from __future__ import annotations

import asyncio
import builtins
import re
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from loguru import logger

from pai.files.placer import PathPlacer, place_path
from pai.observability.tracer import get_tracer, lifecycle_trace_id
from pai.watch.models import CONDITIONS, MAX_CONTEXT_LINE_BYTES, MAX_CONTEXT_LINES, MAX_CONTEXT_TOTAL_BYTES, WatchSpec

ACTIVE = "active"
TERMINAL = ("finished", "error", "stopped", "expired")
MAX_WATCHES_PER_USER = 20
OFFLINE_GRACE_SECONDS = 180.0
SWEEP_EVERY_SECONDS = 30.0
MIN_PACE_SAMPLES = 2  # two samples are needed to estimate a pace
SHORT_DURATION_SECONDS = 90  # below this a duration is shown in seconds
LONG_DURATION_SECONDS = 5400  # at or above this a duration is shown in hours


def utcnow() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- storage


class WatchStore(Protocol):
    async def save(self, record: dict[str, Any]) -> None: ...
    async def load_all(self, limit: int = 1000) -> list[dict[str, Any]]: ...
    async def delete(self, watch_id: str) -> None: ...


class MemoryWatchStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def save(self, record: dict[str, Any]) -> None:
        self.rows[record["id"]] = dict(record)

    async def load_all(self, limit: int = 1000) -> list[dict[str, Any]]:
        return [dict(r) for r in list(self.rows.values())[:limit]]

    async def delete(self, watch_id: str) -> None:
        self.rows.pop(watch_id, None)


class Notifier(Protocol):
    async def notify(self, user_id: str, title: str, body: str, data: dict[str, Any]) -> None: ...


# --------------------------------------------------------------------------- pure logic


def _s(v: Any, n: int) -> str:
    return str(v)[:n]


def clean_sample(report: dict[str, Any]) -> dict[str, Any]:
    """What we keep from a device report: known keys, bounded sizes. A device is trusted to report on its own
    watches, not to stuff arbitrary data into the database."""
    out: dict[str, Any] = {}
    p = report.get("process")
    if isinstance(p, dict):
        out["process"] = {
            k: v
            for k, v in {
                "running": bool(p.get("running")),
                "pid": p.get("pid") if isinstance(p.get("pid"), int) else None,
                "name": _s(p.get("name") or "", 100) or None,
                "rss_mb": round(float(p["rss_mb"]), 1) if isinstance(p.get("rss_mb"), (int, float)) else None,
                "cpu_percent": round(float(p["cpu_percent"]), 1)
                if isinstance(p.get("cpu_percent"), (int, float))
                else None,
                "uptime_seconds": int(p["uptime_seconds"])
                if isinstance(p.get("uptime_seconds"), (int, float))
                else None,
            }.items()
            if v is not None
        }
    lg = report.get("log")
    if isinstance(lg, dict):
        out["log"] = {
            k: v
            for k, v in {
                "size": lg.get("size") if isinstance(lg.get("size"), int) else None,
                "idle_seconds": int(lg["idle_seconds"]) if isinstance(lg.get("idle_seconds"), (int, float)) else None,
            }.items()
            if v is not None
        }
    prog = report.get("progress")
    if isinstance(prog, dict):
        out["progress"] = {_s(k, 40): _s(v, 100) for k, v in list(prog.items())[:10]}
    if report.get("detail"):
        out["detail"] = _s(report["detail"], 300)
    if report.get("matched"):
        out["matched"] = _s(report["matched"], 300)
    return out


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_context(raw: Any, now: datetime) -> dict[str, Any] | None:
    """What we keep of the last lines a device sends with a final report: text only, at most MAX_CONTEXT_LINES lines,
    MAX_CONTEXT_LINE_BYTES per line, MAX_CONTEXT_TOTAL_BYTES in all (the newest lines win). The device has already
    redacted them; this is only the server's own bound. A refusal ("could not capture it") is kept as a short note."""
    if not isinstance(raw, dict):
        return None
    lines: list[str] = []
    total = 0
    for item in reversed(raw.get("lines") if isinstance(raw.get("lines"), list) else []):
        if not isinstance(item, str):
            continue
        text = _CTRL.sub("", item).encode("utf-8", "replace")[:MAX_CONTEXT_LINE_BYTES].decode("utf-8", "ignore")
        size = len(text.encode("utf-8"))
        if len(lines) >= MAX_CONTEXT_LINES or total + size > MAX_CONTEXT_TOTAL_BYTES:
            break
        lines.append(text)
        total += size
    lines.reverse()
    note = _s(_CTRL.sub(" ", raw["note"]), 200) if isinstance(raw.get("note"), str) and raw["note"] else None
    if not lines and not note:
        return None
    return {"lines": lines, "note": note, "captured_at": now.isoformat()}


# (progress value, its total): the pairs a training log usually prints. Named groups in the user's progress pattern.
PACE_KEYS = (
    ("step", "total"),
    ("step", "steps"),
    ("step", "max_steps"),
    ("iter", "total"),
    ("epoch", "epochs"),
    ("epoch", "total_epochs"),
    ("current", "total"),
    ("done", "total"),
)
PACE_MIN_SPAN = 60.0  # seconds of history before an estimate is worth showing


def _num(v: Any) -> float | None:
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def update_pace(rec: dict[str, Any], progress: dict[str, Any], now: datetime) -> None:
    """Remember how the progress counter has moved, so "how long is left?" can be answered."""
    flags = rec.setdefault("flags", {})
    for key, total_key in PACE_KEYS:
        v, total = _num(progress.get(key)), _num(progress.get(total_key))
        if v is not None and total and total > 0:
            break
    else:
        flags.pop("pace", None)
        return
    pace = flags.get("pace")
    if not pace or pace.get("key") != key:
        pace = flags["pace"] = {"key": key, "total": total, "samples": []}
    pace["total"] = total
    samples = pace["samples"]
    if samples and v < samples[-1][1]:
        samples.clear()  # the job restarted: old pace means nothing
    if not samples or v > samples[-1][1]:
        samples.append([now.timestamp(), v])
    del samples[:-30]


def eta_seconds(rec: dict[str, Any], now: datetime | None = None) -> int | None:
    pace = (rec.get("flags") or {}).get("pace")
    if not pace or len(pace.get("samples") or []) < MIN_PACE_SAMPLES or rec.get("status") != ACTIVE:
        return None
    (t0, v0), (t1, v1) = pace["samples"][0], pace["samples"][-1]
    if t1 - t0 < PACE_MIN_SPAN or v1 <= v0:
        return None
    rate = (v1 - v0) / (t1 - t0)
    left = (pace["total"] - v1) / rate
    since = (now or utcnow()).timestamp() - t1
    return int(max(left - since, 0))


def _dur(seconds: float) -> str:
    s = int(max(seconds, 0))
    if s < SHORT_DURATION_SECONDS:
        return f"{s} s"
    if s < LONG_DURATION_SECONDS:
        return f"{s // 60} min"
    if s < 2 * 86400:
        return f"{s // 3600} h {(s % 3600) // 60} min"
    return f"{s // 86400} d {(s % 86400) // 3600} h"


def summarize(rec: dict[str, Any], now: datetime | None = None) -> str:
    """One plain sentence: the answer to "how is my <watch> going?"."""
    now = now or utcnow()
    status, cond, sample = rec.get("status"), rec.get("condition", "ok"), rec.get("sample") or {}
    name = rec.get("name") or "the watch"
    prog = sample.get("progress") or {}
    prog_txt = ", ".join(f"{k} {v}" for k, v in prog.items())
    parts: list[str] = []
    if status == "finished":
        parts.append(f"{name} finished")
    elif status == "error":
        parts.append(f"{name} failed" + (f": {sample['matched']}" if sample.get("matched") else ""))
    elif status == "stopped":
        parts.append(f"{name} is no longer being watched")
    elif status == "expired":
        parts.append(f"{name}: watching ended after its time limit")
    elif cond == "device_offline":
        parts.append(f"{name}: the device is offline, last news {_age(rec, now)} ago")
    elif cond == "stalled":
        parts.append(f"{name} looks stuck")
    elif cond == "not_found":
        parts.append(f"{name}: the process was not found yet")
    else:
        p = sample.get("process") or {}
        if p.get("running") is False:
            parts.append(f"{name}: the process is not running")
        else:
            up = p.get("uptime_seconds")
            parts.append(f"{name} is running" + (f" (up {_dur(up)})" if up else ""))
    if prog_txt:
        parts.append(prog_txt)
    eta = eta_seconds(rec, now)
    if eta is not None and cond == "ok":
        parts.append(f"about {_dur(eta)} left")
    lg = sample.get("log") or {}
    if lg.get("idle_seconds") is not None and status == ACTIVE:
        parts.append(f"log last written {_dur(lg['idle_seconds'])} ago")
    if status == ACTIVE and rec.get("last_checked_at") and cond != "device_offline":
        parts.append(f"checked {_age(rec, now)} ago")
    return " · ".join(parts)


def _age(rec: dict[str, Any], now: datetime) -> str:
    at = rec.get("last_checked_at")
    return _dur((now - at).total_seconds()) if at else "a while"


def _event(
    kind: str, rec: dict[str, Any], title: str, body: str, *, quiet: bool = False, now: datetime
) -> dict[str, Any]:
    return {
        "kind": kind,
        "title": title[:120],
        "body": body[:400],
        "quiet": quiet,
        "at": now.isoformat(),
        "watch_id": rec["id"],
    }


def apply_report(rec: dict[str, Any], report: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    """Fold a device report into ``rec`` (in place). Returns the event worth telling the user, if any."""
    if rec.get("status") != ACTIVE:
        return None  # a late report for a watch that already ended
    cond = report.get("condition")
    cond = cond if cond in CONDITIONS else "ok"
    prev = rec.get("condition") or "ok"
    spec = WatchSpec.model_validate(rec["spec"])
    rec["last_checked_at"] = now
    rec["sample"] = clean_sample(report)
    update_pace(rec, rec["sample"].get("progress") or {}, now)
    rec["condition"] = cond
    flags = rec.setdefault("flags", {})
    flags.pop("lost", None)  # it spoke, so it is not lost any more
    name = rec.get("name") or spec.describe()
    sample = rec["sample"]

    if cond == "finished":
        rec["status"], rec["finished_at"] = "finished", now
        ev = _event("finished", rec, f"✅ {name} finished", summarize({**rec, "status": "finished"}, now), now=now)
    elif cond == "error":
        rec["status"], rec["finished_at"] = "error", now
        why = sample.get("matched") or sample.get("detail") or "it reported an error"
        ev = _event("error", rec, f"⚠️ {name} failed", why, now=now)
    elif cond == "stalled":
        ev = None
        if prev != "stalled" and spec.notify_stall:
            idle = (sample.get("log") or {}).get("idle_seconds")
            ev = _event(
                "stalled",
                rec,
                f"⏸ {name} looks stuck",
                f"No new log output for {_dur(idle)}." if idle else "No new log output.",
                now=now,
            )
    else:
        ev = None
        if prev in ("stalled", "device_offline"):
            ev = _event("recovered", rec, f"{name} is moving again", summarize(rec, now), quiet=True, now=now)
    if ev:
        rec["last_event"] = ev
    if cond in ("finished", "error") and spec.context_on_failure:
        # Kept apart from the sample and the event: it is never part of a summary, a notification or a capability
        # result (those can reach a model); only the owner's REST call (`failure_context`) returns the lines.
        saved = clean_context(report.get("context"), now)
        if saved:
            flags["failure_context"] = saved
    return ev


# --------------------------------------------------------------------------- service


class WatchService:
    def __init__(
        self,
        *,
        store: WatchStore,
        devices: Any,
        notifier: Notifier | None = None,
        clock: Callable[[], datetime] = utcnow,
        offline_grace: float = OFFLINE_GRACE_SECONDS,
        context_retention_hours: float = 48.0,
        finished_retention_days: float = 30.0,
        path_placer: PathPlacer | None = None,
    ) -> None:
        self._path_placer = path_placer
        self._store = store
        self._devices = devices  # DeviceManager: get(id), is_connected(id), send(id, frame), list_devices(user)
        self._notifier = notifier
        self._clock = clock
        self._grace = offline_grace
        self._retention = timedelta(hours=context_retention_hours)
        self._keep_finished = timedelta(days=finished_retention_days)
        self._watches: dict[str, dict[str, Any]] = {}
        self._trace_at: dict[
            str, float
        ] = {}  # watch id -> when its trace started (a watch loaded after a restart has none)
        self._reports: dict[str, int] = {}  # watch id -> samples received (counted, not traced)
        self._loop_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def place_path(self, device_id: str, text: str) -> str:
        """The real path a folder name in a watch's log path means on its device (design PAI-PLG-015, 5.6)."""
        return await place_path(self._path_placer, device_id, text)

    # ----- lifecycle
    async def start(self) -> None:
        try:
            for rec in await self._store.load_all():
                self._watches[rec["id"]] = rec
        except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            logger.warning("watch: could not load saved watches: {}", exc)
        self._loop_task = asyncio.create_task(self._sweep_loop(), name="watch.sweep")
        logger.info("watch: {} watch(es) loaded", len(self._watches))

    async def shutdown(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)

    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_EVERY_SECONDS)
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                logger.exception("watch sweep failed")

    # ----- queries (always scoped to the owner)
    def _own(self, user_id: str, watch_id: str) -> dict[str, Any]:
        rec = self._watches.get(watch_id)
        if rec is None or rec["user_id"] != user_id:
            raise KeyError(f"watch {watch_id!r} not found")  # same answer for "missing" and "not yours"
        return rec

    def view(self, rec: dict[str, Any]) -> dict[str, Any]:
        now = self._clock()
        return {
            "id": rec["id"],
            "name": rec["name"],
            "device_id": rec["device_id"],
            "status": rec["status"],
            "condition": rec.get("condition", "ok"),
            "spec": rec["spec"],
            "summary": summarize(rec, now),
            "progress": (rec.get("sample") or {}).get("progress") or {},
            "eta_seconds": eta_seconds(rec, now),
            "running_for_seconds": int((now - rec["created_at"]).total_seconds()),
            "last_event": rec.get("last_event"),
            "failure_context": self._context_state(rec),
            "created_at": rec["created_at"].isoformat(),
            "last_checked_at": rec["last_checked_at"].isoformat() if rec.get("last_checked_at") else None,
            "finished_at": rec["finished_at"].isoformat() if rec.get("finished_at") else None,
            "expires_at": rec["expires_at"].isoformat() if rec.get("expires_at") else None,
        }

    def _context_state(self, rec: dict[str, Any]) -> dict[str, Any]:
        """Whether it is on and whether lines are saved: never the lines (this view reaches chat and the planner)."""
        saved = (rec.get("flags") or {}).get("failure_context")
        spec = rec.get("spec") or {}
        out: dict[str, Any] = {
            "enabled": bool(spec.get("context_on_failure")),
            "saved": bool(saved and saved.get("lines")),
            "noted": bool(saved and saved.get("note")),
        }  # a flag only: the note text is for the app
        if saved:
            at = datetime.fromisoformat(saved["captured_at"])
            out["captured_at"], out["expires_at"] = saved["captured_at"], (at + self._retention).isoformat()
        return out

    def failure_context(self, user_id: str, watch_id: str) -> dict[str, Any]:
        """The saved last lines of a failed job, for the owner's app only (REST). Not used by any capability."""
        rec = self._own(user_id, watch_id)
        saved = (rec.get("flags") or {}).get("failure_context") or {}
        if not saved:
            return {"lines": [], "note": None, "captured_at": None, "expires_at": None}
        at = datetime.fromisoformat(saved["captured_at"])
        return {
            "lines": list(saved.get("lines") or []),
            "note": saved.get("note"),
            "captured_at": saved["captured_at"],
            "expires_at": (at + self._retention).isoformat(),
        }

    def list(self, user_id: str, *, active_only: bool = False) -> builtins.list[dict[str, Any]]:
        rows = [
            r for r in self._watches.values() if r["user_id"] == user_id and (not active_only or r["status"] == ACTIVE)
        ]
        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return [self.view(r) for r in rows]

    def get(self, user_id: str, watch_id: str) -> dict[str, Any]:
        return self.view(self._own(user_id, watch_id))

    # ----- tracing: one trace per watch (it outlives every request that touches it)
    def _open_trace(self, rec: dict[str, Any], spec: WatchSpec) -> None:
        self._trace_at[rec["id"]] = get_tracer().open_lifecycle(
            lifecycle_trace_id("watch", rec["id"]),
            "watch.run",
            {
                "user_id": rec["user_id"],
                "watch_id": rec["id"],
                "device_id": rec["device_id"],
                "interval_seconds": spec.interval_seconds,
                "expires_after_hours": spec.expires_after_hours,
                "watches_process": spec.process is not None,
                "watches_log": spec.log is not None,
                "failure_context": spec.context_on_failure,
            },
        )  # never the process name or the log path

    @staticmethod
    def _in_trace(rec: dict[str, Any]) -> AbstractContextManager[Any]:
        return get_tracer().resume(lifecycle_trace_id("watch", rec["id"]))

    def _end_trace(self, rec: dict[str, Any]) -> None:
        status = rec["status"]
        get_tracer().close_lifecycle(
            lifecycle_trace_id("watch", rec["id"]),
            "watch.run",
            started_at=self._trace_at.pop(rec["id"], None),
            status={"error": "failed", "stopped": "cancelled"}.get(status, "completed"),
            attributes={
                "watch_status": status,
                "condition": rec.get("condition"),
                "report_count": self._reports.pop(rec["id"], 0),
            },
        )

    # ----- commands
    async def create(
        self, user_id: str, *, device_id: str, name: str, spec: WatchSpec, source_device_id: str | None = None
    ) -> dict[str, Any]:
        from pai.security.remote_access import remote_access_denial

        denial = await remote_access_denial(
            self._devices, user_id=user_id, target_device_id=device_id, source_device_id=source_device_id, kind="invoke"
        )
        if denial is not None:
            raise PermissionError(denial.message)
        async with self._lock:
            if (
                sum(1 for r in self._watches.values() if r["user_id"] == user_id and r["status"] == ACTIVE)
                >= MAX_WATCHES_PER_USER
            ):
                raise ValueError(f"you already have {MAX_WATCHES_PER_USER} active watches; stop one first")
            now = self._clock()
            rec = {
                "id": f"wch_{uuid.uuid4().hex[:12]}",
                "user_id": user_id,
                "device_id": device_id,
                "name": (name or spec.describe())[:120],
                "spec": spec.model_dump(mode="json"),
                "status": ACTIVE,
                "condition": "ok",
                "sample": {},
                "last_event": None,
                "flags": {},
                "created_at": now,
                "last_checked_at": None,
                "finished_at": None,
                "expires_at": now + timedelta(hours=spec.expires_after_hours),
            }
            self._watches[rec["id"]] = rec
            await self._store.save(rec)
        self._open_trace(rec, spec)
        with self._in_trace(rec):
            async with get_tracer().span("watch.create", watch_id=rec["id"], device_id=device_id):
                await self.sync_device(device_id)
        return self.view(rec)

    async def stop(self, user_id: str, watch_id: str) -> dict[str, Any]:
        rec = self._own(user_id, watch_id)
        if rec["status"] == ACTIVE:
            rec["status"], rec["finished_at"] = "stopped", self._clock()
            await self._store.save(rec)
            with self._in_trace(rec):
                async with get_tracer().span("watch.stop", watch_id=rec["id"], device_id=rec["device_id"]):
                    await self.sync_device(rec["device_id"])
            self._end_trace(rec)
        return self.view(rec)

    async def set_failure_context(
        self, user_id: str, watch_id: str, *, enabled: bool, lines: int = 20
    ) -> dict[str, Any]:
        """The owner's explicit choice (app): keep the last lines of this job's log if it fails. Never from chat."""
        rec = self._own(user_id, watch_id)
        if rec["status"] != ACTIVE:
            raise ValueError("this watch is over; failure context can only be changed while it is running")
        spec = WatchSpec.model_validate({**rec["spec"], "context_on_failure": bool(enabled), "context_lines": lines})
        rec["spec"] = spec.model_dump(mode="json")
        if not enabled:
            (rec.get("flags") or {}).pop("failure_context", None)
        await self._store.save(rec)
        await self.sync_device(rec["device_id"])  # the device restarts the watch with the new spec
        return self.view(rec)

    async def forget(self, user_id: str, watch_id: str) -> None:
        rec = self._own(user_id, watch_id)
        if rec["status"] == ACTIVE:
            await self.stop(user_id, watch_id)
        self._watches.pop(watch_id, None)
        await self._store.delete(watch_id)

    # ----- device side
    async def sync_device(self, device_id: str) -> None:
        """Give the device the full list of watches it should run now (it replaces what it had)."""
        async with get_tracer().span("watch.sync_device", device_id=device_id) as span:
            try:
                if not await self._devices.is_connected(device_id):
                    span.set_attribute("connected", False)
                    return
                active = [
                    {"id": r["id"], "spec": r["spec"]}
                    for r in self._watches.values()
                    if r["device_id"] == device_id and r["status"] == ACTIVE
                ]
                span.set_attribute("connected", True)
                span.set_attribute("watch_count", len(active))
                await self._devices.send(device_id, {"type": "watch.set", "watches": active})
            except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                span.set_error(f"{type(exc).__name__}: {exc}")  # logged, not raised: a dead socket is not fatal
                logger.debug("watch: could not sync device {}: {}", device_id, exc)

    async def on_report(self, device_id: str, report: dict[str, Any]) -> dict[str, Any] | None:
        """A ``watch.report`` event from a device. Only the device the watch runs on may report on it."""
        rec = self._watches.get(str(report.get("watch_id") or ""))
        if rec is None or rec["device_id"] != device_id:
            logger.debug(
                "watch: ignoring report for unknown/foreign watch {} from {}", report.get("watch_id"), device_id
            )
            return None
        ev = apply_report(rec, report, self._clock())
        await self._store.save(rec)
        self._reports[rec["id"]] = self._reports.get(rec["id"], 0) + 1  # samples are counted; only changes are spans
        if ev is None and rec["status"] == ACTIVE:
            return ev
        with self._in_trace(rec):
            async with get_tracer().span(
                "watch.event",
                watch_id=rec["id"],
                device_id=device_id,
                event=(ev or {}).get("kind"),
                watch_status=rec["status"],
                condition=rec.get("condition"),
            ):
                if rec["status"] != ACTIVE:
                    await self.sync_device(device_id)  # tell the device to stop checking it
                if ev:
                    await self._tell(rec, ev)
        if rec["status"] != ACTIVE:
            self._end_trace(rec)
        return ev

    async def sweep(self) -> None:
        """Time-based events: the device went quiet (lost), or the watch ran out of time (expired)."""
        now = self._clock()
        for rec in list(self._watches.values()):
            saved = (rec.get("flags") or {}).get("failure_context")
            if saved and now - datetime.fromisoformat(saved["captured_at"]) >= self._retention:
                rec["flags"].pop("failure_context", None)  # retention: the lines are deleted, the record stays
                await self._store.save(rec)
            if rec["status"] != ACTIVE:
                ended = rec.get("finished_at") or rec.get("last_checked_at") or rec["created_at"]
                if now - ended >= self._keep_finished:  # a long-finished watch is deleted (never an active one)
                    self._watches.pop(rec["id"], None)
                    try:
                        await self._store.delete(rec["id"])
                    except Exception as exc:  # noqa: BLE001 - boundary: logged/reported, defined fallback
                        logger.warning("watch: could not delete old watch {}: {}", rec["id"], exc)
                continue
            if rec.get("expires_at") and now >= rec["expires_at"]:
                rec["status"], rec["finished_at"] = "expired", now
                await self._store.save(rec)
                with self._in_trace(rec):
                    async with get_tracer().span(
                        "watch.event", watch_id=rec["id"], event="expired", watch_status="expired"
                    ):
                        await self.sync_device(rec["device_id"])
                        await self._tell(
                            rec,
                            _event(
                                "expired",
                                rec,
                                f"{rec['name']}: stopped watching",
                                "It ran past its time limit. Ask me to watch it again if it is still going.",
                                now=now,
                            ),
                        )
                self._end_trace(rec)
                continue
            last = rec.get("last_checked_at") or rec["created_at"]
            silent = (now - last).total_seconds()
            if silent > max(
                self._grace, 3 * WatchSpec.model_validate(rec["spec"]).interval_seconds
            ) and not rec.setdefault("flags", {}).get("lost"):
                rec["flags"]["lost"] = True
                rec["condition"] = "device_offline"
                ev = _event(
                    "lost",
                    rec,
                    f"📡 {rec['name']}: no news from the device",
                    f"The device has not reported for {_dur(silent)}; it may be offline.",
                    now=now,
                )
                rec["last_event"] = ev
                await self._store.save(rec)
                with self._in_trace(rec):
                    async with get_tracer().span(
                        "watch.event",
                        watch_id=rec["id"],
                        event="lost",
                        silent_seconds=int(silent),
                        condition="device_offline",
                    ):
                        await self._tell(rec, ev)

    async def _tell(self, rec: dict[str, Any], ev: dict[str, Any]) -> None:
        if ev.get("quiet") or self._notifier is None:
            return
        async with get_tracer().span("watch.notify", watch_id=rec["id"], event=ev["kind"]) as span:
            try:
                await self._notifier.notify(
                    rec["user_id"],
                    ev["title"],
                    ev["body"],
                    {"type": "watch", "watch_id": rec["id"], "event": ev["kind"]},
                )
            # a failed push must never lose the event itself
            except Exception as exc:  # noqa: BLE001 - boundary: logged, event kept
                span.set_error(f"{type(exc).__name__}: {exc}")
                logger.warning("watch: notification failed for {}: {}", rec["id"], exc)
