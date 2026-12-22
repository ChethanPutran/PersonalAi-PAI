"""One agent run: its state, live inbox, event log and lifecycle transitions.

All methods run on the event loop (no threads). The ReAct loop drives a run; the runtime and
the API talk to it through ``post_user_message`` / ``pause`` / ``resume``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from loguru import logger

from pai.agent.errors import AgentLimitError, AgentStateError
from pai.agent.events import EventLog
from pai.agent.models import AgentEvent, AgentEventKind, AgentInfo, AgentSpec, AgentState, utcnow
from pai.agent.tools import ToolRegistry

MAX_USER_MESSAGE = 4000
MAX_UNREAD_MESSAGES = 50
NAME_MAX_CHARS = 60  # an unnamed agent is called after the start of its goal

EventHook = Callable[["AgentRun", AgentEvent], Awaitable[None]]


class AgentRun:
    def __init__(
        self,
        *,
        id: str,
        user_id: str,
        session_id: str | None,
        spec: AgentSpec,
        tools: ToolRegistry,
        hook: EventHook | None = None,
    ) -> None:
        self.id = id
        self.user_id = user_id
        self.session_id = session_id
        self.spec = spec
        self.tools = tools
        self.name = spec.name or (spec.goal[:NAME_MAX_CHARS] + ("…" if len(spec.goal) > NAME_MAX_CHARS else ""))
        self.state = AgentState.PENDING
        self.created_at: datetime = utcnow()
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.steps = 0
        self.denied_calls: set[str] = set()  # tool + args the user/policy refused: never executed again (ISS-0177)
        self.denials = 0
        self.prompt_tokens_estimated = 0  # run budget, see AgentLimits.max_prompt_tokens (ISS-0179)
        self.result: str | None = None
        self.error: str | None = None
        self.pending_question: str | None = None
        self.log = EventLog()
        self.task: asyncio.Task[None] | None = None
        self._inbox: asyncio.Queue[str] = asyncio.Queue(maxsize=MAX_UNREAD_MESSAGES)
        self._paused = False
        self.pause_reason: str | None = None
        self.saved_tool_names: list[
            str
        ] = []  # set for a run restored from the store (its registry is rebuilt on resume)
        self.restored = False
        self._resume = asyncio.Event()
        self._resume.set()
        self._hook = hook

    # ── snapshots ────────────────────────────────────────────────────────
    def info(self) -> AgentInfo:
        return AgentInfo(
            id=self.id,
            name=self.name,
            goal=self.spec.goal,
            state=self.state,
            tools=self.tools.names() or self.saved_tool_names,
            steps=self.steps,
            created_at=self.created_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
            result=self.result,
            error=self.error,
            pending_question=self.pending_question,
            session_id=self.session_id,
            last_seq=self.log.last_seq,
            device_id=self.spec.device_id,
            pause_reason=self.pause_reason,
        )

    def record(self, max_events: int = 300) -> dict[str, Any]:
        """Everything the store needs to show this run later and to seed the loop when it is resumed."""

        def iso(d: datetime | None) -> str | None:
            return d.isoformat() if d else None

        return {
            "id": self.id,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "name": self.name,
            "state": self.state.value,
            "spec": self.spec.model_dump(mode="json"),
            "tools": self.tools.names() or self.saved_tool_names,
            "steps": self.steps,
            "result": self.result,
            "error": self.error,
            "pause_reason": self.pause_reason,
            "last_seq": self.log.last_seq,
            "events": [e.wire() for e in self.log.snapshot(limit=max_events)],
            "created_at": iso(self.created_at),
            "started_at": iso(self.started_at),
            "finished_at": iso(self.finished_at),
        }

    # ── events / state ───────────────────────────────────────────────────
    async def emit(self, kind: AgentEventKind, **data: Any) -> AgentEvent:
        event = await self.log.append(kind, data)
        if self._hook is not None:
            try:
                await self._hook(self, event)
            except Exception as exc:  # noqa: BLE001 - observers must never break a run
                logger.warning("agent {} event hook failed: {}", self.id, exc)
        return event

    async def set_state(self, state: AgentState, **data: Any) -> None:
        if self.state.terminal or state == self.state:
            return
        self.state = state
        if state is AgentState.RUNNING and self.started_at is None:
            self.started_at = utcnow()
        if state.terminal:
            self.finished_at = utcnow()
            self.pending_question = None
        await self.emit(AgentEventKind.STATE, state=state.value, **data)
        if state.terminal:
            await self.log.close()

    async def complete(self, result: str) -> None:
        if self.state.terminal:
            return
        self.result = result
        await self.emit(AgentEventKind.FINAL, result=result)
        await self.set_state(AgentState.COMPLETED)

    async def fail(self, reason: str) -> None:
        if self.state.terminal:
            return
        self.error = reason
        await self.emit(AgentEventKind.ERROR, fatal=True, error=reason)
        await self.set_state(AgentState.FAILED, error=reason)

    async def mark_cancelled(self) -> None:
        await self.set_state(AgentState.CANCELLED)

    # ── talking to the agent ─────────────────────────────────────────────
    async def post_user_message(self, text: str) -> None:
        if self.state.terminal:
            raise AgentStateError(f"agent is {self.state.value}; it can no longer receive messages")
        text = (text or "").strip()
        if not text:
            raise ValueError("message is empty")
        text = text[:MAX_USER_MESSAGE]
        try:
            self._inbox.put_nowait(text)
        except asyncio.QueueFull:
            raise AgentLimitError("the agent has too many unread messages; wait for it to catch up") from None
        await self.emit(AgentEventKind.USER, text=text)

    def drain_inbox(self) -> list[str]:
        out: list[str] = []
        while True:
            try:
                out.append(self._inbox.get_nowait())
            except asyncio.QueueEmpty:
                return out

    async def ask(self, question: str, options: list[str] | None, timeout: float) -> str | None:
        """Block until the user answers. Returns None on timeout.

        Messages the user sent while the model was still deciding to ask are returned at once
        (they are the freshest thing the user said); otherwise the next message is the answer.
        """
        queued = self.drain_inbox()
        if queued:
            return "\n".join(queued)
        self.pending_question = question
        await self.set_state(AgentState.WAITING_USER)
        await self.emit(AgentEventKind.QUESTION, question=question, options=options or [])
        try:
            return await asyncio.wait_for(self._inbox.get(), timeout)
        except TimeoutError:
            return None
        finally:
            self.pending_question = None
            if not self.state.terminal:
                self.state = AgentState.PAUSED if self._paused else AgentState.RUNNING
                await self.emit(AgentEventKind.STATE, state=self.state.value)

    # ── pause / resume (cooperative: takes effect at the next step) ──────
    @property
    def paused(self) -> bool:
        return self._paused

    async def pause(self, reason: str | None = None) -> None:
        if self.state.terminal:
            raise AgentStateError(f"agent is {self.state.value}")
        if self._paused:
            return
        self._paused = True
        self.pause_reason = reason
        self._resume.clear()
        if self.state is AgentState.RUNNING:
            await self.set_state(AgentState.PAUSED)

    async def resume(self) -> None:
        if self.state.terminal:
            raise AgentStateError(f"agent is {self.state.value}")
        if not self._paused:
            return
        self._paused = False
        self.pause_reason = None
        self._resume.set()
        if self.state is AgentState.PAUSED:
            await self.set_state(AgentState.RUNNING)

    async def wait_if_paused(self) -> None:
        while self._paused:
            await self._resume.wait()
