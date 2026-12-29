"""Trace store — ring buffer + JSONL persistence + live SSE subscribers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import time
from collections import OrderedDict, deque
from collections.abc import Collection
from pathlib import Path
from typing import Any

from loguru import logger

from pai_trace.events import TraceEvent, TraceSummary, trace_channel
from pai_trace.redact import redact_text

# Cap the write queue so a slow disk can't grow memory unboundedly.
# 5000 events is ~2-3 seconds of typical traffic, more than enough to
# bridge any I/O hiccup while still bounding damage if the writer stalls.
_WRITE_QUEUE_MAX = 5000

# Subscribers (SSE connections) each get their own queue. 512 events
# is plenty for one admin UI; if it falls behind, we drop the oldest
# so the newest events are always shown.
_SUBSCRIBER_QUEUE_MAX = 512

# Full text of values the trace view shows cut ("view complete"): one file per value under
# <persist_dir>/<day>/<trace_id>.blobs/<ref>.txt, plus a small in-memory cache for the newest ones.
_BLOB_MAX_CHARS = 1_000_000
_BLOB_CACHE_BYTES = 8_000_000
_SAFE = re.compile(r"[A-Za-z0-9_\-]{1,80}")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_SWEEP_INTERVAL_S = 3600.0
_MAX_DELETED_IDS = 10_000
_CUT_REF = re.compile(r"…\[\+\d+, full:([0-9a-f]{16})\]$")
_REF = re.compile(r"[0-9a-f]{16}")


class TraceStore:
    """Ring buffer + optional JSONL persistence + live subscribers."""

    def __init__(
        self,
        *,
        max_traces: int = 500,
        max_events_per_trace: int = 2000,
        persist_dir: str | None = "data/traces",
        retention_days: int = 7,
    ) -> None:
        self.max_traces = max_traces
        self.max_events_per_trace = max_events_per_trace
        self.persist_dir = Path(persist_dir) if persist_dir else None
        self.retention_days = retention_days

        self._last_sweep = 0.0
        self._deleted: OrderedDict[str, None] = OrderedDict()  # ids whose late events are dropped (see `delete`)
        self._blob_cache: OrderedDict[tuple[str, str], str] = OrderedDict()
        self._blob_cache_bytes = 0
        self._events: OrderedDict[str, deque[TraceEvent]] = OrderedDict()
        self._summaries: dict[str, TraceSummary] = {}
        self._subs: list[asyncio.Queue[TraceEvent | None]] = []

        self._write_queue: asyncio.Queue[TraceEvent | None] = asyncio.Queue(
            maxsize=_WRITE_QUEUE_MAX,
        )
        self._writer_task: asyncio.Task[None] | None = None
        self._shutdown_event = asyncio.Event()

        if self.persist_dir:
            self.persist_dir.mkdir(parents=True, exist_ok=True)

    # -------------------- lifecycle --------------------

    async def start(self) -> None:
        """
        Rehydrate from disk and start the writer.

        Safe to call twice — the second call is a no-op if the writer
        is already running.
        """
        if self._writer_task is not None:
            logger.debug("TraceStore already started — ignoring")
            return

        # Reset the shutdown flag so a fresh start works after a stop()
        self._shutdown_event.clear()

        if self.persist_dir:
            await asyncio.to_thread(self.sweep)
            await self._load_recent_files(days=self.retention_days)

        self._writer_task = asyncio.create_task(
            self._writer_loop(),
            name="trace-store-writer",
        )
        logger.info("TraceStore writer started → {}", self.persist_dir)

    async def stop(self) -> None:
        """
        Stop the writer and wake every SSE subscriber.

        Order matters:
          1. Set the shutdown flag so generators exit on their next tick
          2. Push sentinel `None` to every subscriber queue
          3. Signal the writer to flush and exit
          4. Wait for the writer with a bounded timeout

        Once this returns, no SSE generator should be waiting on a queue
        that never fires — uvicorn's graceful shutdown can proceed
        without hitting its force-close timeout.
        """
        # 1. Signal shutdown — checked by SSE generators on each loop tick
        self._shutdown_event.set()

        # 2. Wake every subscriber with a sentinel
        for q in list(self._subs):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                # If the subscriber is too slow, drop the oldest event
                # to make room for the sentinel — the sentinel is what
                # makes shutdown fast, so it must not be lost.
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass

        # 3. Signal the writer to flush and exit
        if self._writer_task is None:
            return

        try:
            self._write_queue.put_nowait(None)
        except asyncio.QueueFull:
            # Queue is full — drain one slot then force the sentinel in
            try:
                self._write_queue.get_nowait()
                self._write_queue.put_nowait(None)
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                pass

        # 4. Wait for the writer, bounded
        try:
            await asyncio.wait_for(self._writer_task, timeout=5.0)
        except TimeoutError:
            logger.warning("TraceStore writer did not shut down cleanly")
            self._writer_task.cancel()
            try:
                await self._writer_task
            except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001 - shutdown already warned above
                logger.debug("TraceStore writer ended with {}: {}", type(exc).__name__, exc)
        finally:
            self._writer_task = None

        logger.info("TraceStore shutdown complete")

    @property
    def is_shutting_down(self) -> bool:
        return self._shutdown_event.is_set()

    # -------------------- rehydration --------------------

    async def _load_recent_files(self, days: int = 7) -> None:
        """Rehydrate in-memory buffer from JSONL files on disk."""
        if not self.persist_dir or not self.persist_dir.exists():
            return

        cutoff = time.time() - (days * 86400)
        loaded = 0

        day_dirs = sorted(
            (p for p in self.persist_dir.iterdir() if p.is_dir()),
            reverse=True,
        )

        for day_dir in day_dirs:
            files = sorted(
                day_dir.glob("*.jsonl"),
                key=lambda f: f.stat().st_mtime,
                reverse=True,
            )
            for jsonl_file in files:
                if loaded >= self.max_traces:
                    break
                try:
                    if jsonl_file.stat().st_mtime < cutoff:
                        continue

                    events: list[TraceEvent] = []
                    for line in jsonl_file.read_text(
                        encoding="utf-8",
                    ).splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            events.append(TraceEvent(**data))
                        except Exception as exc:  # noqa: BLE001 - a corrupt line is skipped
                            logger.debug("Skipping unreadable trace line in {}: {}", jsonl_file, exc)
                            continue

                    if not events:
                        continue

                    for ev in events:
                        self._replay(ev)
                    loaded += 1

                except Exception as exc:  # noqa: BLE001 - one unreadable trace file must not stop the load
                    logger.warning(
                        "Failed to load trace file {}: {}",
                        jsonl_file,
                        exc,
                    )

            if loaded >= self.max_traces:
                break

        logger.info(
            "TraceStore rehydrated {} trace(s) from disk ({} day window)",
            loaded,
            days,
        )

    def _replay(self, event: TraceEvent) -> None:
        """Insert a historical event without re-writing it to disk."""
        self._record_event(event, fan_out=False)

    # -------------------- append (hot path) --------------------

    def append(self, event: TraceEvent) -> None:
        """Record a live event — in memory, to subscribers, and to disk."""
        if event.trace_id in self._deleted:
            return
        if event.error:
            event.error = redact_text(event.error)  # error text can carry tokens/passwords (ISS-0056)
        self._record_event(event, fan_out=True)

    def _record_event(self, event: TraceEvent, *, fan_out: bool) -> None:
        """
        Shared event-recording logic used by both `append` (live) and
        `_replay` (rehydration).

        Keeping this in one place means the summary-building logic
        can't drift between the two paths — a bug class that previously
        required fixing twice.
        """
        events = self._events.get(event.trace_id)
        if events is None:
            events = deque(maxlen=self.max_events_per_trace)
            self._events[event.trace_id] = events
            self._evict()

        events.append(event)
        self._update_summary(event)

        if not fan_out:
            return

        # Live fan-out to SSE subscribers
        dead: list[asyncio.Queue[TraceEvent | None]] = []
        for q in self._subs:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    dead.append(q)
        for q in dead:
            try:
                self._subs.remove(q)
            except ValueError:
                pass

        # Persist — best effort, never blocks the caller
        if self._writer_task is not None:
            try:
                self._write_queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def _update_summary(self, event: TraceEvent) -> None:
        """Update the per-trace summary that backs the admin list view."""
        s = self._summaries.get(event.trace_id)
        if s is None:
            s = TraceSummary(
                trace_id=event.trace_id,
                name=(event.name if event.kind == "trace.start" else event.trace_id),
                user_id=event.attributes.get("user_id"),
                started_at=event.timestamp,
                ended_at=None,
                duration_ms=None,
                status="running",
                event_count=0,
                error_count=0,
                has_llm=False,
                has_tool=False,
            )
            self._summaries[event.trace_id] = s

        if event.kind == "trace.start" and s.name == s.trace_id:
            s.name = event.name  # voice STT spans are recorded before the trace itself starts
        if event.kind == "trace.start" and not s.mode:
            s.mode = str(event.attributes.get("mode") or "")
            s.goal = str(event.attributes.get("goal") or "")[:200]
        if event.kind == "trace.start" and not s.channel:
            s.channel = str(trace_channel(event.name, event.attributes))
            device = event.attributes.get("source_device_id") or event.attributes.get("device_id")
            s.device_id = str(device or "")[:80]
        s.event_count += 1
        if event.error:
            s.error_count += 1
        if event.kind == "llm.request":
            s.has_llm = True
            s.llm_calls += 1
        if event.kind == "tool.call":
            s.has_tool = True
        if event.kind == "span.end" and event.name in ("voice.stt", "voice.tts"):
            cost = event.attributes.get("cost_usd")  # speech is billed per second / character, not per token
            if isinstance(cost, (int, float)):
                s.cost_usd = round(s.cost_usd + float(cost), 8)
        if event.kind == "llm.response":
            tokens, cost = event.attributes.get("total_tokens"), event.attributes.get("cost_usd")
            if isinstance(tokens, (int, float)):
                s.total_tokens += int(tokens)
            if isinstance(cost, (int, float)):
                s.cost_usd = round(s.cost_usd + float(cost), 8)
        if event.kind == "trace.end":
            s.ended_at = event.timestamp
            s.duration_ms = event.duration_ms
            s.status = event.attributes.get("status", "completed")
            if s.status not in ("completed", "failed", "cancelled"):
                s.status = "completed"

    def _evict(self) -> None:
        while len(self._events) > self.max_traces:
            old, _ = self._events.popitem(last=False)
            self._summaries.pop(old, None)

    # -------------------- retention --------------------

    def sweep(self, today: float | None = None) -> int:
        """Delete day folders (trace files and their full-value blobs) older than `retention_days`.

        Folders are named by UTC day (YYYY-MM-DD); anything else in `persist_dir` is left alone. Returns the
        number of folders removed. Never raises: a folder that cannot be removed is retried at the next sweep.
        """
        self._last_sweep = time.monotonic()
        if not self.persist_dir or not self.persist_dir.exists():
            return 0
        cutoff = time.strftime(
            "%Y-%m-%d", time.gmtime((today if today is not None else time.time()) - self.retention_days * 86400)
        )
        removed = 0
        for d in self.persist_dir.iterdir():
            if d.is_dir() and _DAY.fullmatch(d.name) and d.name < cutoff:
                try:
                    shutil.rmtree(d)
                    removed += 1
                except OSError as exc:
                    logger.warning("Could not remove old trace folder {}: {}", d, exc)
        if removed:
            logger.info("Trace retention: removed {} day folder(s) older than {} days", removed, self.retention_days)
        return removed

    def find(self, **attributes: Any) -> list[str]:
        """Ids of the traces held in memory whose start carries all these attributes."""
        return [
            trace_id
            for trace_id, events in self._events.items()
            if any(
                e.kind == "trace.start" and all(e.attributes.get(k) == v for k, v in attributes.items()) for e in events
            )
        ]

    async def delete(self, trace_ids: Collection[str], *, prefixes: Collection[str] = ()) -> int:
        """Delete these traces, and every trace whose id starts with one of ``prefixes``: memory, files and full values.

        A trace that is still being written stays deleted: its later events are dropped. Returns the traces removed.
        Raises ``OSError`` when a file cannot be removed (call again)."""
        wanted = {t for t in trace_ids if _SAFE.fullmatch(t or "")}
        starts = tuple(p for p in prefixes if _SAFE.fullmatch(p or ""))
        if starts:
            wanted |= {t for t in self._events if t.startswith(starts)}
        for trace_id in wanted:
            self._deleted[trace_id] = None
            self._events.pop(trace_id, None)
            self._summaries.pop(trace_id, None)
        while len(self._deleted) > _MAX_DELETED_IDS:
            self._deleted.popitem(last=False)
        for key in [k for k in self._blob_cache if k[0] in wanted or (starts and k[0].startswith(starts))]:
            self._blob_cache_bytes -= len(self._blob_cache.pop(key))
        on_disk = await asyncio.to_thread(self._delete_files, wanted, starts)
        return len(wanted | on_disk) if starts else len(wanted)

    def _delete_files(self, wanted: set[str], starts: tuple[str, ...]) -> set[str]:
        found: set[str] = set()
        if (not wanted and not starts) or not self.persist_dir or not self.persist_dir.exists():
            return found
        for day in self.persist_dir.iterdir():
            if not day.is_dir() or not _DAY.fullmatch(day.name):
                continue
            for path in day.iterdir():
                if path.suffix not in (".jsonl", ".blobs"):
                    continue
                if path.stem in wanted or (starts and path.stem.startswith(starts)):
                    found.add(path.stem)
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink(missing_ok=True)
        return found

    async def _maybe_sweep(self) -> None:
        if self.persist_dir and time.monotonic() - self._last_sweep >= _SWEEP_INTERVAL_S:
            await asyncio.to_thread(self.sweep)

    # -------------------- full values ("view complete") --------------------

    def put_blob(self, trace_id: str, text: str) -> str | None:
        """Keep the complete text of a value the event stores cut; returns its reference (None if unsafe id)."""
        if not _SAFE.fullmatch(trace_id or ""):
            return None
        if trace_id in self._deleted:
            return None
        text = redact_text(text[:_BLOB_MAX_CHARS])  # the tracer redacts first; this keeps a direct caller honest too
        ref = hashlib.sha1(text.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:16]
        key = (trace_id, ref)
        if key in self._blob_cache:
            self._blob_cache.move_to_end(key)
            return ref
        self._blob_cache[key] = text
        self._blob_cache_bytes += len(text)
        while self._blob_cache_bytes > _BLOB_CACHE_BYTES and len(self._blob_cache) > 1:
            _, old = self._blob_cache.popitem(last=False)
            self._blob_cache_bytes -= len(old)
        if self.persist_dir:
            day = time.strftime("%Y-%m-%d", time.gmtime())
            path = self.persist_dir / day / f"{trace_id}.blobs" / f"{ref}.txt"

            def _write() -> None:
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if not path.exists():
                        path.write_text(text, encoding="utf-8")
                except OSError as exc:
                    logger.warning("Failed to persist trace blob {}/{}: {}", trace_id, ref, exc)

            try:
                asyncio.get_running_loop().run_in_executor(None, _write)
            except RuntimeError:
                _write()
        return ref

    def get_blob(self, trace_id: str, ref: str) -> str | None:
        if not _SAFE.fullmatch(trace_id or "") or not _REF.fullmatch(ref or ""):
            return None
        hit = self._blob_cache.get((trace_id, ref))
        if hit is not None:
            return hit
        if self.persist_dir and self.persist_dir.exists():
            for path in self.persist_dir.glob(f"*/{trace_id}.blobs/{ref}.txt"):
                try:
                    return path.read_text(encoding="utf-8")
                except OSError:
                    continue
        return None

    def restore_full(self, trace_id: str, value: Any) -> Any:
        """`value` with every cut string whose complete text was kept (marker ``…[+N, full:REF]``) replaced by it."""
        if isinstance(value, str):
            m = _CUT_REF.search(value)
            if m:
                full = self.get_blob(trace_id, m.group(1))
                if full is not None:
                    return full
            return value
        if isinstance(value, dict):
            return {k: self.restore_full(trace_id, v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.restore_full(trace_id, v) for v in value]
        return value

    # -------------------- query --------------------

    def get_trace(self, trace_id: str) -> list[TraceEvent]:
        return list(self._events.get(trace_id, []))

    def get_summary(self, trace_id: str) -> TraceSummary | None:
        return self._summaries.get(trace_id)

    def _filtered(
        self,
        *,
        user_id: str | None,
        status: str | None,
        has_error: bool | None,
        has_llm: bool | None,
        has_tool: bool | None,
    ) -> list[TraceSummary]:
        """Every summary that matches the filters, newest first (no paging)."""
        all_s = sorted(
            self._summaries.values(),
            key=lambda s: s.started_at,
            reverse=True,
        )
        if user_id:
            all_s = [s for s in all_s if s.user_id == user_id]
        if status:
            all_s = [s for s in all_s if s.status == status]
        if has_error is True:
            all_s = [s for s in all_s if s.error_count > 0]
        if has_error is False:
            all_s = [s for s in all_s if s.error_count == 0]
        if has_llm is not None:
            all_s = [s for s in all_s if s.has_llm == has_llm]
        if has_tool is not None:
            all_s = [s for s in all_s if s.has_tool == has_tool]
        return all_s

    def list_traces(
        self,
        *,
        user_id: str | None = None,
        status: str | None = None,
        has_error: bool | None = None,
        has_llm: bool | None = None,
        has_tool: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[TraceSummary]:
        """One page of the matching summaries, newest first."""
        all_s = self._filtered(user_id=user_id, status=status, has_error=has_error, has_llm=has_llm, has_tool=has_tool)
        return all_s[offset : offset + limit]

    def count_traces(
        self,
        *,
        user_id: str | None = None,
        status: str | None = None,
        has_error: bool | None = None,
        has_llm: bool | None = None,
        has_tool: bool | None = None,
    ) -> int:
        """How many summaries match the filters, whatever the page (the list's ``total``)."""
        return len(
            self._filtered(user_id=user_id, status=status, has_error=has_error, has_llm=has_llm, has_tool=has_tool)
        )

    # -------------------- subscribers --------------------

    def subscribe(self) -> asyncio.Queue[TraceEvent | None]:
        q: asyncio.Queue[TraceEvent | None] = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_MAX)
        # If we're already shutting down, don't hand out a queue that
        # will never receive an event — the caller would block until
        # their timeout. Push the sentinel immediately.
        if self._shutdown_event.is_set():
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass
        self._subs.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[TraceEvent | None]) -> None:
        try:
            self._subs.remove(q)
        except ValueError:
            pass

    # -------------------- persistence --------------------

    async def _writer_loop(self) -> None:
        buffer: dict[str, list[TraceEvent]] = {}
        last_flush = time.perf_counter()
        FLUSH_INTERVAL = 2.0
        FLUSH_MAX = 200

        async def flush() -> None:
            nonlocal buffer
            if not buffer:
                return
            snapshot = buffer
            buffer = {}
            for tid, events in snapshot.items():
                try:
                    await self._persist(tid, events)
                except Exception as exc:  # noqa: BLE001 - a failed write is logged; the other traces still flush
                    logger.warning(
                        "Failed to persist trace {}: {}",
                        tid,
                        exc,
                    )

        while True:
            try:
                item = await asyncio.wait_for(
                    self._write_queue.get(),
                    timeout=FLUSH_INTERVAL,
                )
            except TimeoutError:
                await flush()
                await self._maybe_sweep()
                last_flush = time.perf_counter()
                continue

            # Sentinel → shutdown
            if item is None:
                await flush()
                return

            buffer.setdefault(item.trace_id, []).append(item)
            total = sum(len(v) for v in buffer.values())
            if total >= FLUSH_MAX or (time.perf_counter() - last_flush) >= FLUSH_INTERVAL:
                await flush()
                await self._maybe_sweep()
                last_flush = time.perf_counter()

    async def _persist(
        self,
        trace_id: str,
        events: list[TraceEvent],
    ) -> None:
        if not self.persist_dir or trace_id in self._deleted:
            return
        day = time.strftime("%Y-%m-%d", time.gmtime(events[0].timestamp))
        day_dir = self.persist_dir / day
        day_dir.mkdir(parents=True, exist_ok=True)
        path = day_dir / f"{trace_id}.jsonl"

        def _write() -> None:
            with path.open("a", encoding="utf-8") as f:
                for ev in events:
                    f.write(json.dumps(ev.to_dict(), default=str) + "\n")

        await asyncio.get_event_loop().run_in_executor(None, _write)
