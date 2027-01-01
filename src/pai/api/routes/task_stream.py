"""Shared live-status streaming for a chat session (WebSocket and SSE).

Both transports show the same thing: every ``task.*``, ``dag.*`` and ``approval.*`` event whose
payload carries this ``session_id`` AND the caller's ``user_id``. The subscribe / filter /
bounded-queue logic and the session-ownership rule live here so the two transports cannot
drift apart.

Why both: session ids are not secrets and not all of them have a chat-session row
(``tester:<user_id>``, ``schedule:<id>``), so the session check alone let any signed-in user
read another user's task parameters and results (ISS-0435). An event without a ``user_id`` is
dropped (fail closed); every publisher of these sets one.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from enum import StrEnum
from typing import Any

from loguru import logger
from pydantic import BaseModel
from sqlalchemy import select

from pai.api.stream_stop import wait_or_stop
from pai.storage.models import ChatSessionModel
from pai_bus import Event

STREAM_PATTERNS: tuple[str, ...] = ("task.*", "dag.*", "approval.*")
SSE_HEARTBEAT_SECONDS = 15.0
SSE_RETRY_MS = 3000


class StreamedEvent(BaseModel):
    """One event as shown to a client."""

    event: str  # e.g. "task.started", "dag.task_finished"
    data: dict[str, Any]  # the event-bus payload (free-form by nature)

    def ws_payload(self) -> dict[str, Any]:
        # Flat payload + "event". ("type" is taken: task payloads carry the task's own type.)
        return {**self.data, "event": self.event}

    def sse_frame(self, event_id: int) -> str:
        body = json.dumps(self.data, default=str)
        return f"id: {event_id}\nevent: {self.event}\ndata: {body}\n\n"


class StreamAccess(StrEnum):
    OK = "ok"
    FORBIDDEN = "forbidden"  # session belongs to another user
    UNAVAILABLE = "unavailable"  # no event bus


async def session_owned_by_other(context: Any, session_id: str, user_id: str) -> bool:
    """True when ``session_id`` is an existing chat session of ANOTHER user.

    Used wherever a request names a session id: a caller may use a new id or one of their own,
    never someone else's (their task events would show in that user's session stream).
    """
    async with context.database.session() as db:
        result = await db.execute(select(ChatSessionModel.user_id).where(ChatSessionModel.id == session_id))
        owner = result.scalar_one_or_none()
    return owner is not None and owner != user_id


async def check_stream_access(context: Any, session_id: str, user_id: str) -> StreamAccess:
    """A not-yet-existing session is allowed (the first POST creates it under the caller);
    an existing one must belong to ``user_id``. Events are ALSO filtered by user
    (``SessionEventStream``), so an id without a row shows only the caller's own events."""
    if await session_owned_by_other(context, session_id, user_id):
        return StreamAccess.FORBIDDEN
    if context.orchestrator.event_bus is None:
        return StreamAccess.UNAVAILABLE
    return StreamAccess.OK


class SessionEventStream:
    """``async with SessionEventStream(bus, session_id, user_id=uid) as s: ev = await s.next()``.

    Only events of this session that belong to ``user_id`` are queued.

    The bus awaits each handler and does not isolate slow ones, so the handler only
    pushes to a bounded local queue (drop-oldest on overflow) that the transport drains.
    """

    def __init__(
        self,
        event_bus: Any,
        session_id: str,
        *,
        user_id: str,
        maxsize: int = 100,
        patterns: tuple[str, ...] = STREAM_PATTERNS,
    ) -> None:
        self._bus, self._session_id, self._patterns = event_bus, session_id, patterns
        self._user_id = user_id
        self._queue: asyncio.Queue[StreamedEvent] = asyncio.Queue(maxsize=maxsize)
        self._sub_ids: list[str] = []

    async def __aenter__(self) -> SessionEventStream:
        self._sub_ids = [await self._bus.subscribe(p, self._on_event) for p in self._patterns]
        return self

    async def __aexit__(self, *exc: Any) -> None:
        for sub_id in self._sub_ids:  # best effort: the bus may already be shut down
            with contextlib.suppress(Exception):
                await self._bus.unsubscribe(sub_id)
        self._sub_ids = []

    async def _on_event(self, event: Event) -> None:
        if event.data.get("session_id") != self._session_id:
            return
        if event.data.get("user_id") != self._user_id:
            return  # another user's event under the same id, or no owner: never shown
        item = StreamedEvent(event=getattr(event.event_type, "value", str(event.event_type)), data=dict(event.data))
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._queue.put_nowait(item)
            except asyncio.QueueFull:
                pass

    async def next(self) -> StreamedEvent:
        return await self._queue.get()

    async def next_or_none(self, timeout: float, stop: asyncio.Event | None = None) -> StreamedEvent | None:
        """The next event, or ``None`` after ``timeout`` or as soon as ``stop`` is set."""
        return await wait_or_stop(self._queue.get(), timeout=timeout, stop=stop)


async def sse_events(
    stream: SessionEventStream,
    *,
    session_id: str,
    is_disconnected: Callable[[], Awaitable[bool]],
    heartbeat_seconds: float = SSE_HEARTBEAT_SECONDS,
    stop: asyncio.Event | None = None,
) -> AsyncIterator[str]:
    """The text/event-stream body. Each event carries a per-connection ``id:``; a comment
    heartbeat keeps proxies from closing an idle connection and lets us notice a
    disconnect. (The bus is live-only, so ``Last-Event-ID`` cannot replay missed events.)"""
    yield f"retry: {SSE_RETRY_MS}\n\n"
    yield f": connected session={session_id}\n\n"
    event_id = 0
    idle = 0.0
    # Short slices notice a client that went away; ``stop`` (the server's shutdown event) wakes the wait at
    # once, so an idle stream does not outlive the shutdown (ISS-0445).
    slice_s = min(1.0, heartbeat_seconds)
    while True:
        if stop is not None and stop.is_set():
            logger.debug("SSE stream for session {} ending: server shutting down", session_id)
            return
        item = await stream.next_or_none(slice_s, stop)
        if stop is not None and stop.is_set() and item is None:
            logger.debug("SSE stream for session {} ending: server shutting down", session_id)
            return
        if await is_disconnected():
            logger.debug("SSE client for session {} went away", session_id)
            return
        if item is None:
            idle += slice_s
            if idle >= heartbeat_seconds:
                idle = 0.0
                yield ": keep-alive\n\n"
            continue
        idle = 0.0
        event_id += 1
        yield item.sse_frame(event_id)


# ============================================================================
# Per-USER task event stream  (GET /tasks/events)
# ============================================================================


class ReadyFrame(BaseModel):
    """``event: ready`` — the stream is live; ``seq`` is the newest event the server has."""

    seq: int
    replayed: int = 0


class ResyncFrame(BaseModel):
    """``event: resync`` — events were lost (too old / server restarted / client too slow).
    Reload the task list once; the stream continues from ``seq``."""

    seq: int
    reason: str


def _frame(event_id: int, name: str, body: BaseModel | dict[str, Any]) -> str:
    payload = body.model_dump_json() if isinstance(body, BaseModel) else json.dumps(body, default=str)
    return f"id: {event_id}\nevent: {name}\ndata: {payload}\n\n"


def parse_resume_point(last_event_id: str | None, after: int | None) -> int | None:
    """Where the client says it left off: ``Last-Event-ID`` wins, then ``?after=``; else None
    (a fresh connection). A malformed header is treated as fresh."""
    if last_event_id is not None and last_event_id.strip():
        try:
            return max(0, int(last_event_id.strip()))
        except ValueError:
            return None
    return after if after is None or after >= 0 else 0


async def user_task_sse(
    log: Any,  # TaskEventLog
    user_id: str,
    resume_after: int | None,
    *,
    is_disconnected: Callable[[], Awaitable[bool]],
    stop: asyncio.Event | None = None,
    heartbeat_seconds: float = SSE_HEARTBEAT_SECONDS,
) -> AsyncIterator[str]:
    """SSE body for ONE user's events: replay what was missed, then stream live.

    Subscribes BEFORE replaying so nothing can fall in between; events seen twice are dropped
    by seq. Only ``user_id``'s log is ever read, so there is no cross-user path.
    """
    sub = await log.subscribe(user_id)
    try:
        yield f"retry: {SSE_RETRY_MS}\n\n"
        sent = resume_after or 0
        replayed = 0
        if resume_after is None:
            sent = await log.latest_seq(user_id)
        else:
            result = await log.replay(user_id, resume_after)
            if result.gap:
                sent = result.latest_seq
                yield _frame(sent, "resync", ResyncFrame(seq=sent, reason="history_unavailable"))
            else:
                for ev in result.events:
                    if ev.seq > sent:
                        sent = ev.seq
                        replayed += 1
                        yield _frame(ev.seq, ev.event, ev.data)
        yield _frame(sent, "ready", ReadyFrame(seq=sent, replayed=replayed))

        idle = 0.0
        slice_s = min(1.0, heartbeat_seconds)
        while True:
            if stop is not None and stop.is_set():
                return
            # ``stop`` (the server's shutdown event) wakes an idle wait at once (ISS-0445).
            item = await wait_or_stop(sub.get(slice_s), timeout=None, stop=stop)
            if item is None and stop is not None and stop.is_set():
                return
            if await is_disconnected():
                return
            if sub.needs_resync:
                sub.clear_resync()
                latest = await log.latest_seq(user_id)
                sent = max(sent, latest)
                idle = 0.0
                yield _frame(sent, "resync", ResyncFrame(seq=sent, reason="slow_consumer"))
                continue
            if item is None:
                idle += slice_s
                if idle >= heartbeat_seconds:
                    idle = 0.0
                    yield ": keep-alive\n\n"
                continue
            if item.seq <= sent:  # already delivered by the replay
                continue
            idle = 0.0
            sent = item.seq
            yield _frame(item.seq, item.event, item.data)
    finally:
        await sub.close()
