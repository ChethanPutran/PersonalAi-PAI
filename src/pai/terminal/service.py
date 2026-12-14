"""Relay between a viewer (app / admin panel) and a shell running on one of the owner's devices.

Nothing here stores or logs what is typed or printed: output is forwarded frame by frame and dropped. The service only
knows who may open a session (the owner, with the device's switch on, after re-entering the password), keeps a
single-use ticket for the viewer's WebSocket, and ends sessions when the device goes away, the switch goes off, the
viewer leaves or the session sits idle.

Frames, viewer -> backend (JSON text)        {"type": "input", "data": "<text>"} {"type": "resize", "cols", "rows"}
                                             {"type": "close"}
Frames, backend -> viewer                    {"type": "ready"} {"type": "output", "data": "<base64 bytes>"}
                                             {"type": "exit", "code": int|null, "reason": str}
Frames, backend -> device                    terminal.open / terminal.input / terminal.resize / terminal.close
Frames, device -> backend                    terminal.output / terminal.exit
"""

from __future__ import annotations

import asyncio
import builtins
import secrets
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from pai.channels.tickets import TicketStore
from pai.observability.tracer import get_tracer, lifecycle_trace_id

MAX_SESSIONS_PER_DEVICE = 3
IDLE_TIMEOUT_S = 15 * 60
MAX_SESSION_S = 8 * 60 * 60
MAX_INPUT_BYTES = 16 * 1024
MAX_OUTPUT_QUEUE = 256  # frames waiting for a slow viewer; past this the session is ended
PASSWORD_FAILURES = 5  # wrong passwords allowed per user ...
PASSWORD_WINDOW_S = 300  # ... in this many seconds
SESSION_ID_PREFIX = "trm_"


class TerminalError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Session:
    id: str
    user_id: str
    device_id: str
    created: float
    last_input: float
    attached: bool = False
    closed: bool = False
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=lambda: asyncio.Queue(MAX_OUTPUT_QUEUE))


Audit = Callable[..., None]
SendToDevice = Callable[[str, dict[str, Any]], Awaitable[Any]]


class TerminalService:
    def __init__(
        self, *, send_to_device: SendToDevice, audit: Audit, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._send = send_to_device
        self._audit = audit
        self._clock = clock
        self._sessions: dict[str, Session] = {}
        self._tickets = TicketStore(ttl_s=60.0)
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._sweeper: asyncio.Task[None] | None = None
        self._end_tasks: set[asyncio.Task[None]] = set()  # strong refs so a pending end() is not garbage collected
        # Tracing: one trace per session. Only SIZES and COUNTS of what flows are kept; nothing typed or printed is ever
        # stored or logged (see this package's README), so no span or counter carries content.
        self._trace_at: dict[str, float] = {}
        self._stats: dict[str, dict[str, int]] = {}

    @staticmethod
    def _trace_id(session_id: str) -> str:
        return lifecycle_trace_id("terminal", session_id)

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._sweeper is None:
            self._sweeper = asyncio.create_task(self._sweep(), name="terminal-sweeper")

    async def shutdown(self) -> None:
        if self._sweeper is not None:
            self._sweeper.cancel()
            self._sweeper = None
        for s in list(self._sessions.values()):
            await self.end(s.id, "the server is shutting down")

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await self._sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one failed pass must not end the sweeper for good; logged
                logger.exception("terminal sweeper: pass failed, will retry")

    async def _sweep_once(self) -> None:
        now = self._clock()
        for s in list(self._sessions.values()):
            if now - s.last_input > IDLE_TIMEOUT_S:
                await self.end(s.id, "closed: no input for 15 minutes")
            elif now - s.created > MAX_SESSION_S:
                await self.end(s.id, "closed: the session reached its time limit")

    # ------------------------------------------------------------------ password throttle
    def password_locked(self, user_id: str) -> bool:
        window = self._failures[user_id]
        now = self._clock()
        while window and now - window[0] > PASSWORD_WINDOW_S:
            window.popleft()
        return len(window) >= PASSWORD_FAILURES

    def password_failed(self, user_id: str) -> None:
        self._failures[user_id].append(self._clock())

    def password_ok(self, user_id: str) -> None:
        self._failures.pop(user_id, None)

    # ------------------------------------------------------------------ create / attach
    def create(self, user_id: str, device_id: str) -> dict[str, Any]:
        """The caller has checked: owner, switch on, device connected, password. Returns the session and its ticket."""
        if sum(1 for s in self._sessions.values() if s.device_id == device_id) >= MAX_SESSIONS_PER_DEVICE:
            raise TerminalError(
                f"this device already has {MAX_SESSIONS_PER_DEVICE} terminals open; close one first", 409
            )
        sid = SESSION_ID_PREFIX + secrets.token_hex(8)
        now = self._clock()
        self._sessions[sid] = Session(id=sid, user_id=user_id, device_id=device_id, created=now, last_input=now)
        self._audit("opened", user_id=user_id, device_id=device_id, session_id=sid)
        self._trace_at[sid] = get_tracer().open_lifecycle(
            self._trace_id(sid), "terminal.run", {"user_id": user_id, "device_id": device_id, "session_id": sid}
        )
        self._stats[sid] = {"input_batches": 0, "input_bytes": 0, "output_frames": 0, "output_bytes": 0}
        return {"session_id": sid, "ticket": self._tickets.issue(user_id, sid), "expires_in": 60}

    def new_ticket(self, user_id: str, session_id: str) -> dict[str, Any]:
        s = self._owned(user_id, session_id)
        if s.attached:
            raise TerminalError("this terminal already has a viewer", 409)
        return {"session_id": s.id, "ticket": self._tickets.issue(user_id, s.id), "expires_in": 60}

    def redeem(self, ticket: str, session_id: str) -> str | None:
        return self._tickets.redeem(ticket, session_id)

    def _owned(self, user_id: str, session_id: str) -> Session:
        s = self._sessions.get(session_id)
        if s is None or s.user_id != user_id:  # someone else's session is "not found", never "forbidden"
            raise TerminalError("terminal not found", 404)
        return s

    def list(self, user_id: str, device_id: str | None = None) -> builtins.list[dict[str, Any]]:
        return [
            {
                "session_id": s.id,
                "device_id": s.device_id,
                "attached": s.attached,
                "age_s": int(self._clock() - s.created),
            }
            for s in self._sessions.values()
            if s.user_id == user_id and (device_id is None or s.device_id == device_id)
        ]

    async def attach(self, user_id: str, session_id: str, cols: int, rows: int) -> Session:
        s = self._owned(user_id, session_id)
        if s.attached or s.closed:
            raise TerminalError("this terminal already has a viewer", 409)
        s.attached = True
        tracer = get_tracer()
        with tracer.resume(self._trace_id(s.id)):
            async with tracer.span("terminal.attach", device_id=s.device_id, session_id=s.id) as span:
                try:
                    await self._send(
                        s.device_id,
                        {
                            "type": "terminal.open",
                            "session_id": s.id,
                            "cols": _clamp(cols, 20, 500, 80),
                            "rows": _clamp(rows, 5, 200, 24),
                        },
                    )
                except Exception as exc:
                    span.set_error(f"{type(exc).__name__}: the device could not be reached")
                    await self.end(s.id, "the device could not be reached")
                    raise TerminalError("the device is not reachable", 409) from exc
        return s

    # ------------------------------------------------------------------ viewer -> device
    async def viewer_frame(self, session_id: str, frame: dict[str, Any]) -> None:
        s = self._sessions.get(session_id)
        if s is None or s.closed:
            return
        kind = frame.get("type")
        if kind == "input":
            data = frame.get("data")
            if not isinstance(data, str) or not data or len(data.encode("utf-8")) > MAX_INPUT_BYTES:
                return
            s.last_input = self._clock()
            st = self._stats.get(s.id)
            if st is not None:
                st["input_batches"] += 1
                st["input_bytes"] += len(data.encode("utf-8"))
            await self._to_device(s, {"type": "terminal.input", "session_id": s.id, "data": data})
        elif kind == "resize":
            cols, rows = frame.get("cols"), frame.get("rows")
            if (
                isinstance(cols, int)
                and isinstance(rows, int)
                and not isinstance(cols, bool)
                and not isinstance(rows, bool)
            ):
                await self._to_device(
                    s,
                    {
                        "type": "terminal.resize",
                        "session_id": s.id,
                        "cols": _clamp(cols, 20, 500, 80),
                        "rows": _clamp(rows, 5, 200, 24),
                    },
                )
        elif kind == "close":
            await self.end(s.id, "closed by the viewer")

    async def _to_device(self, s: Session, frame: dict[str, Any]) -> None:
        try:
            await self._send(s.device_id, frame)
        except Exception:  # noqa: BLE001 - boundary: logged/reported, defined fallback
            await self.end(s.id, "the device went offline")

    # ------------------------------------------------------------------ device -> viewer
    async def on_device_frame(self, device_id: str, frame: dict[str, Any]) -> None:
        s = self._sessions.get(str(frame.get("session_id")))
        if s is None or s.device_id != device_id or s.closed:  # a device can only speak for its own sessions
            return
        kind = frame.get("type")
        if kind == "terminal.output":
            data = frame.get("data")
            if isinstance(data, str):
                st = self._stats.get(s.id)
                if st is not None:
                    st["output_frames"] += 1
                    st["output_bytes"] += len(data.encode("utf-8"))
                self._push(s, {"type": "output", "data": data})
        elif kind == "terminal.ready":
            now = time.time()
            get_tracer().record_span(
                self._trace_id(s.id),
                "terminal.ready",
                start=now,
                end=now,
                attributes={"device_id": s.device_id, "since_open_ms": round((self._clock() - s.created) * 1000, 1)},
            )
            self._push(s, {"type": "ready"})
        elif kind == "terminal.exit":
            code = frame.get("code")
            reason = str(frame.get("reason") or "the shell ended")[:200]
            await self.end(
                s.id,
                reason,
                code=code if isinstance(code, int) and not isinstance(code, bool) else None,
                tell_device=False,
            )

    def _push(self, s: Session, frame: dict[str, Any]) -> None:
        try:
            s.queue.put_nowait(frame)
        except asyncio.QueueFull:  # a viewer that cannot keep up: end it rather than buffer without bound
            end_task = asyncio.create_task(self.end(s.id, "closed: the viewer could not keep up"))
            self._end_tasks.add(end_task)
            end_task.add_done_callback(self._end_tasks.discard)

    async def next_frame(self, s: Session) -> dict[str, Any]:
        return await s.queue.get()

    # ------------------------------------------------------------------ ending
    async def end(self, session_id: str, reason: str, *, code: int | None = None, tell_device: bool = True) -> None:
        s = self._sessions.pop(session_id, None)
        if s is None or s.closed:
            return
        s.closed = True
        self._tickets.revoke_channel(session_id)
        if tell_device:
            try:
                await self._send(s.device_id, {"type": "terminal.close", "session_id": s.id})
            except Exception as exc:  # noqa: BLE001 - boundary: best effort, device may be gone
                logger.debug("terminal.close frame to device {} failed: {}", s.device_id, exc)
        # The exit frame must reach a viewer even if its queue is full: make room.
        while True:
            try:
                s.queue.put_nowait({"type": "exit", "code": code, "reason": reason})
                break
            except asyncio.QueueFull:
                try:
                    s.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
        self._audit(
            "closed",
            user_id=s.user_id,
            device_id=s.device_id,
            session_id=s.id,
            reason=reason,
            seconds=int(self._clock() - s.created),
        )
        failed = reason.startswith(
            ("the device could not", "the device went offline", "closed: the viewer could not keep up")
        )
        stats = self._stats.pop(s.id, None) or {}
        get_tracer().close_lifecycle(
            self._trace_id(s.id),
            "terminal.run",
            started_at=self._trace_at.pop(s.id, None),
            status="failed" if failed else "cancelled" if "turned terminal access off" in reason else "completed",
            error=reason if failed else None,
            attributes={
                "reason": reason,
                "exit_code": code,
                "seconds": int(self._clock() - s.created),
                **stats,
            },
        )

    async def detach(self, session_id: str) -> None:
        """The viewer's WebSocket ended: a shell nobody watches is closed."""
        await self.end(session_id, "the viewer disconnected")

    async def device_disconnected(self, device_id: str) -> None:
        for s in [s for s in self._sessions.values() if s.device_id == device_id]:
            await self.end(s.id, "the device disconnected", tell_device=False)

    async def switch_disabled(self, device_id: str) -> None:
        for s in [s for s in self._sessions.values() if s.device_id == device_id]:
            await self.end(s.id, "the owner turned terminal access off")


def _clamp(value: Any, lo: int, hi: int, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(lo, min(hi, value))
