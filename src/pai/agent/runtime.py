"""AgentRuntime: starts agents on demand and manages them while they run.

Responsibilities: spawn (resolve the tool allowlist, enforce limits), supervise (one asyncio task
per agent, always ending in a terminal state), route the user's live messages, pause / resume /
cancel, expose events for replay, and clean up. Everything is scoped to the owning user.
"""

from __future__ import annotations

import asyncio
import builtins
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger

from pai.agent.errors import AgentLimitError, AgentNotFound
from pai.agent.events import EventLog
from pai.agent.loop import Filter, Guides, LLMClient, PromptTemplate, ReactLoop, RunningNow
from pai.agent.models import AgentEvent, AgentEventKind, AgentInfo, AgentSpec, AgentState
from pai.agent.run import AgentRun
from pai.agent.store import AgentStore
from pai.agent.tools import DENY_PREFIXES, CapabilitySource, CapabilityTool, ToolRegistry, resolve_tool_patterns
from pai.common.manager import Manager
from pai.llm.cost import current_user
from pai.llm.limits import UsageLimitExceeded
from pai_trace.tracer import get_tracer


@dataclass(frozen=True)
class RuntimeLimits:
    max_per_user: int = 3  # concurrently running agents per user
    max_total: int = 20
    retain_finished: int = 100  # finished runs kept for inspection / replay
    finished_ttl_seconds: float = 3600.0
    shutdown_grace_seconds: float = 5.0
    saved_retention_days: float = 30.0  # finished runs older than this are deleted from the saved table


PRUNE_INTERVAL_SECONDS = 3600  # how often saved runs are pruned while the server stays up

#: Event kinds after which the run is saved (low volume: one per step at most).
_SAVE_KINDS = {
    AgentEventKind.STATE,
    AgentEventKind.OBSERVATION,
    AgentEventKind.QUESTION,
    AgentEventKind.USER,
    AgentEventKind.FINAL,
}

#: Event kinds that are also published on the event bus (low volume, no tool arguments/results).
_BUS_KINDS = {AgentEventKind.STATE, AgentEventKind.MESSAGE, AgentEventKind.QUESTION, AgentEventKind.FINAL}


class AgentRuntime(Manager):
    name = "agent_runtime"

    def __init__(
        self,
        *,
        capability_source: CapabilitySource,
        llm: LLMClient,
        prompt: Callable[[], PromptTemplate],
        event_bus: Any = None,
        limits: RuntimeLimits = RuntimeLimits(),
        observation_filter: Filter | None = None,
        response_filter: Filter | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
        store: AgentStore | None = None,
        notifier: Any = None,
    ) -> None:
        super().__init__(event_bus=event_bus)
        self._store = store
        self._notifier = notifier  # async notify(user_id, title, body, data): a push when the app may be closed
        self._source = capability_source
        self._limits = limits
        extra: dict[str, Any] = {}
        if observation_filter:
            extra["observation_filter"] = observation_filter
        if response_filter:
            extra["response_filter"] = response_filter
        self._loop = ReactLoop(llm=llm, prompt=prompt, sleep=sleep, **extra)
        self._runs: dict[str, AgentRun] = {}
        self._last_prune = 0.0

    def use_guides(self, guides: Guides) -> None:
        """Where an agent gets the user's guides for its goal (the skills are built after this runtime)."""
        self._loop.guides = guides

    def use_situation(self, running_now: RunningNow) -> None:
        """Where an agent gets the picture of what is running (the service is built after this runtime)."""
        self._loop.running_now = running_now

    # ── lifecycle ────────────────────────────────────────────────────────
    async def _on_initialize(self) -> None:
        await self._restore_saved()
        self._device_sub: str | None = None
        bus = self._event_bus
        if bus is not None:
            try:
                self._device_sub = await bus.subscribe("device.disconnected", self._on_device_disconnected)
            except Exception as exc:  # noqa: BLE001 - presence is best-effort; agents still run without it
                logger.warning("agent runtime: could not watch device presence: {}", exc)

    # ── saving / restoring ───────────────────────────────────────────────
    async def _persist(self, run: AgentRun) -> None:
        if self._store is None:
            return
        try:
            await self._store.save(run.record())
        except Exception as exc:  # noqa: BLE001 - never let saving break a run
            logger.warning("agent {} not saved: {}", run.id, exc)

    async def _prune_saved(self) -> None:
        """Delete finished runs older than the retention from the saved table (it only ever grew). Best-effort."""
        if self._store is None or self._limits.saved_retention_days <= 0:
            return
        self._last_prune = time.time()
        try:
            gone = await self._store.delete_finished_before(
                datetime.now(UTC) - timedelta(days=self._limits.saved_retention_days)
            )
            if gone:
                logger.info(
                    "agent runtime: deleted {} finished agent run(s) older than {} days",
                    gone,
                    self._limits.saved_retention_days,
                )
        except Exception as exc:  # noqa: BLE001 - best-effort cleanup, logged
            logger.warning("agent runtime: could not clean up old agent runs: {}", exc)

    async def _restore_saved(self) -> None:
        """Bring back what was saved. A run that was still going when the server stopped comes back PAUSED
        (reason ``server_restart``): the app asks the user whether to continue. Finished runs stay readable."""
        if self._store is None:
            return
        await self._prune_saved()
        try:
            records = await self._store.load_all()
        except Exception as exc:  # noqa: BLE001 - saved agents are optional, logged
            logger.warning("agent runtime: could not load saved agents: {}", exc)
            return
        restored = 0
        for rec in records:
            try:
                run = self._restore(rec)
            except Exception as exc:  # noqa: BLE001 - one unreadable record is skipped, logged
                logger.warning("agent runtime: skipping unreadable saved agent {}: {}", rec.get("id"), exc)
                continue
            self._runs[run.id] = run
            restored += 1
            if run.state is AgentState.PAUSED:
                await self._persist(run)
        if restored:
            logger.info("agent runtime: restored {} saved agent(s)", restored)

    def _restore(self, rec: dict[str, Any]) -> AgentRun:
        spec = AgentSpec.model_validate(rec["spec"])
        run = AgentRun(
            id=rec["id"],
            user_id=rec["user_id"],
            session_id=rec.get("session_id"),
            spec=spec,
            tools=ToolRegistry(),
            hook=self._on_event,
        )
        run.name = rec.get("name") or run.name
        run.saved_tool_names = list(rec.get("tools") or [])
        run.restored = True
        run.steps = int(rec.get("steps") or 0)
        run.result, run.error = rec.get("result"), rec.get("error")
        run.log.load([AgentEvent.from_wire(w) for w in rec.get("events") or []])
        for attr in ("created_at", "started_at", "finished_at"):
            v = rec.get(attr)
            if v:
                setattr(run, attr, v if isinstance(v, datetime) else datetime.fromisoformat(str(v)))
        state = AgentState(rec.get("state") or "failed")
        if state.terminal:
            run.state = state
            run.log._closed = True
        else:
            run.state = AgentState.PAUSED
            run._paused = True
            run._resume.clear()
            run.pause_reason = "server_restart"
        return run

    async def _on_device_disconnected(self, event: Any) -> None:
        data = getattr(event, "data", None) or {}
        await self.pause_for_offline_device(str(data.get("user_id") or ""), str(data.get("device_id") or ""))

    async def pause_for_offline_device(self, user_id: str, device_id: str) -> builtins.list[str]:
        """The user's device went away (e.g. the app was closed): stop its agents at the next step instead of
        letting them keep acting unattended. They are only PAUSED (reason ``device_offline``): the app asks the
        user, on return, whether to continue or stop. Returns the ids paused."""
        if not user_id or not device_id:
            return []
        paused: list[str] = []
        for run in list(self._runs.values()):
            if run.user_id != user_id or run.state.terminal or run.spec.device_id != device_id:
                continue
            try:
                await run.pause(reason="device_offline")
                paused.append(run.id)
            except Exception as exc:  # noqa: BLE001 - best-effort pause, logged
                logger.debug("agent {} not paused on device loss: {}", run.id, exc)
        if paused:
            logger.info(
                "agent runtime: paused {} agent(s) of {} (device {} went offline)", len(paused), user_id, device_id
            )
        return paused

    async def _on_shutdown(self) -> None:
        if getattr(self, "_device_sub", None) and self._event_bus is not None:
            try:
                await self._event_bus.unsubscribe(self._device_sub)
            except Exception as exc:  # noqa: BLE001 - best-effort unsubscribe at shutdown
                logger.debug("agent runtime: unsubscribe failed at shutdown: {}", exc)
        tasks = [r.task for r in self._runs.values() if r.task and not r.task.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=self._limits.shutdown_grace_seconds)
        logger.info("agent runtime: stopped {} running agent(s)", len(tasks))

    # ── spawning ─────────────────────────────────────────────────────────
    async def spawn(self, user_id: str, spec: AgentSpec, *, session_id: str | None = None) -> AgentInfo:
        await self._ensure_initialized()
        # The user's tools as of now; the agent gets only the requested subset of these.
        available = await self._source.describe(user_id)
        resolved = resolve_tool_patterns(spec.tools, available.keys())
        registry = ToolRegistry(
            CapabilityTool(self._source, cap, available[cap].get("description", ""), available[cap].get("parameters"))
            for cap in resolved
        )

        if time.time() - self._last_prune > PRUNE_INTERVAL_SECONDS:  # a server that stays up for weeks still cleans up
            await self._prune_saved()
        # No await between the limit check and the insert: concurrent spawns cannot overshoot.
        self._reap()
        live = [r for r in self._runs.values() if not r.state.terminal]
        if sum(1 for r in live if r.user_id == user_id) >= self._limits.max_per_user:
            raise AgentLimitError(
                f"you already have {self._limits.max_per_user} agents running; cancel one or wait for it to finish"
            )
        if len(live) >= self._limits.max_total:
            raise AgentLimitError("the server is running as many agents as it allows; try again shortly")

        run = AgentRun(
            id=f"agt_{uuid.uuid4().hex[:12]}",
            user_id=user_id,
            session_id=session_id,
            spec=spec,
            tools=registry,
            hook=self._on_event,
        )
        self._runs[run.id] = run
        await self._persist(run)
        register = getattr(self._source, "register_agent", None)
        if register is not None:
            register(run.id, resolved)
        run.task = asyncio.create_task(self._supervise(run), name=f"agent:{run.id}")
        logger.info("agent {} spawned for user {} with tools {}", run.id, user_id, resolved)
        return run.info()

    async def _supervise(self, run: AgentRun, *, resume: bool = False) -> None:
        current_user.set(run.user_id)  # this task is the agent's own context: its LLM calls are the user's usage
        # One trace per run (a resumed run gets its own): `agent.model_call` / `agent.tool_call` / `agent.ask_user` spans
        # come from the loop. Each tool call is ALSO traced by the orchestrator under its own id, named in `call_id`.
        trace_id = f"agent_{run.id}" + (f"_resumed_{int(time.time())}" if resume else "")
        try:
            with get_tracer().start_trace(
                "agent.run",
                trace_id="".join(c if c.isalnum() or c in "_-" else "_" for c in trace_id)[:80],
                attributes={
                    "user_id": run.user_id,
                    "agent_id": run.id,
                    "session_id": run.session_id,
                    "name": run.name,
                    "tool_count": len(run.tools.names()),
                    "max_steps": run.spec.limits.max_steps,
                    "resumed": resume,
                },
            ) as trace:
                try:
                    await self._loop.run(run, resume=resume)
                except asyncio.CancelledError:
                    await run.mark_cancelled()
                except UsageLimitExceeded:
                    await run.fail("usage_limit_reached")  # the owner's monthly limit: not a crash
                except Exception as exc:  # noqa: BLE001 - a crashed agent is failed and logged
                    logger.exception("agent {} crashed", run.id)
                    await run.fail(f"internal_error: {type(exc).__name__}")
                trace.set_status("failed" if run.state == AgentState.FAILED else run.state.value)
        finally:
            if not run.state.terminal:
                await run.fail("ended unexpectedly")

    async def _on_event(self, run: AgentRun, event: AgentEvent) -> None:
        if event.kind in _SAVE_KINDS:
            await self._persist(run)
        if event.kind in _BUS_KINDS:
            self._emit(
                f"agent.{event.kind.value}",
                {
                    "agent_id": run.id,
                    "user_id": run.user_id,
                    "session_id": run.session_id,
                    "seq": event.seq,
                    **{k: v for k, v in event.data.items() if k != "args"},
                },
            )
        await self._tell(run, event)

    async def _tell(self, run: AgentRun, event: AgentEvent) -> None:
        """Push the three moments the user is waiting for: the agent asks something, finishes, or stops with an error.
        Best-effort and short; a failed push never touches the run."""
        if self._notifier is None:
            return
        data = event.data
        if event.kind is AgentEventKind.QUESTION:
            title, text = f"❓ {run.name} needs you", str(data.get("question") or "")
        elif event.kind is AgentEventKind.FINAL:
            title, text = f"✅ {run.name} finished", str(data.get("result") or "")
        elif event.kind is AgentEventKind.STATE and data.get("state") == "failed":
            err = str(data.get("error") or "")
            title = f"⚠️ {run.name} stopped"
            text = "Your monthly usage limit was reached." if err == "usage_limit_reached" else err
        else:
            return
        body = " ".join(text.split())[:140] or "Open PAI to see it."
        try:
            await self._notifier.notify(
                run.user_id, title, body, {"type": "agent", "agent_id": run.id, "event": event.kind.value}
            )
        except Exception as exc:  # noqa: BLE001 - notification is best-effort, logged
            logger.warning("agent {}: notification failed: {}", run.id, exc)

    # ── access (always scoped to the owner) ──────────────────────────────
    def _own(self, user_id: str, agent_id: str) -> AgentRun:
        run = self._runs.get(agent_id)
        if run is None or run.user_id != user_id:  # same answer for "missing" and "not yours"
            raise AgentNotFound(f"agent {agent_id!r} not found")
        return run

    def get(self, user_id: str, agent_id: str) -> AgentRun:
        return self._own(user_id, agent_id)

    def info(self, user_id: str, agent_id: str) -> AgentInfo:
        return self._own(user_id, agent_id).info()

    def list(self, user_id: str, state: AgentState | None = None) -> builtins.list[AgentInfo]:
        self._reap()
        runs = [r for r in self._runs.values() if r.user_id == user_id and (state is None or r.state is state)]
        return [r.info() for r in sorted(runs, key=lambda r: r.created_at, reverse=True)]

    def events(
        self, user_id: str, agent_id: str, after: int = 0, limit: int | None = None
    ) -> builtins.list[AgentEvent]:
        return self._own(user_id, agent_id).log.snapshot(after, limit)

    def log(self, user_id: str, agent_id: str) -> EventLog:
        return self._own(user_id, agent_id).log

    async def stream(self, user_id: str, agent_id: str, after: int = 0) -> AsyncIterator[AgentEvent]:
        async for event in self._own(user_id, agent_id).log.stream(after):
            yield event

    # ── talking to / steering an agent ───────────────────────────────────
    async def send(self, user_id: str, agent_id: str, text: str) -> None:
        await self._own(user_id, agent_id).post_user_message(text)

    async def pause(self, user_id: str, agent_id: str) -> AgentInfo:
        run = self._own(user_id, agent_id)
        await run.pause()
        return run.info()

    async def resume(self, user_id: str, agent_id: str) -> AgentInfo:
        run = self._own(user_id, agent_id)
        if run.restored and run.task is None and not run.state.terminal:
            await self._restart_restored(run)
            return run.info()
        await run.resume()
        return run.info()

    async def _restart_restored(self, run: AgentRun) -> None:
        """Resume a run that survived a server restart: rebuild its tools from what the user has NOW (a tool
        that is gone is dropped; none left = it cannot continue), then run the loop again, seeded from its
        saved events."""
        available = await self._source.describe(run.user_id)
        names = [n for n in run.saved_tool_names if n in available]
        if not names:
            await run.fail("cannot resume: none of its tools are available any more")
            return
        for cap in names:
            run.tools.add(
                CapabilityTool(
                    self._source, cap, available[cap].get("description", ""), available[cap].get("parameters")
                )
            )
        register = getattr(self._source, "register_agent", None)
        if register is not None:
            register(run.id, names)
        run.restored = False
        run._paused = False
        run.pause_reason = None
        run._resume.set()
        run.task = asyncio.create_task(self._supervise(run, resume=True), name=f"agent:{run.id}:resumed")

    async def suggest_tools(self, user_id: str, goal: str) -> builtins.list[str]:
        """Which of the user's capabilities fit this goal (same ranking the planner uses); everything the
        agent may use when the goal gives too little to go on. Never includes what agents cannot be given."""
        from pai.planning.capability_select import select_capabilities

        available = await self._source.describe(user_id)
        grantable = {c: v for c, v in available.items() if not c.startswith(DENY_PREFIXES)}
        sel = select_capabilities(goal, grantable, sticky=())
        return [c for c in sorted(sel.ids) if c in grantable][:64]

    async def available_tools(self, user_id: str) -> builtins.list[dict[str, Any]]:
        """What an agent could be given, for a picker: id + description, grantable ones only."""
        available = await self._source.describe(user_id)
        return [
            {"id": c, "description": (v.get("description") or "")[:200]}
            for c, v in sorted(available.items())
            if not c.startswith(DENY_PREFIXES)
        ]

    async def cancel(self, user_id: str, agent_id: str) -> AgentInfo:
        run = self._own(user_id, agent_id)
        if run.task is not None and not run.task.done():
            run.task.cancel()
            await asyncio.wait({run.task}, timeout=self._limits.shutdown_grace_seconds)
        if not run.state.terminal:
            await run.mark_cancelled()
        return run.info()

    async def forget_session(self, user_id: str, session_id: str) -> builtins.list[str]:
        """Stop and delete the agents one chat started (the chat was deleted). Returns their ids."""
        mine = [r.id for r in self._runs.values() if r.user_id == user_id and r.session_id == session_id]
        for agent_id in mine:
            await self.cancel(user_id, agent_id)
            self._runs.pop(agent_id, None)
            if self._store is not None:
                await self._store.delete(agent_id)
        return mine

    # ── housekeeping ─────────────────────────────────────────────────────
    def _reap(self) -> None:
        now = time.time()
        finished = sorted(
            (r for r in self._runs.values() if r.state.terminal), key=lambda r: r.finished_at or r.created_at
        )
        for r in finished:
            age = now - (r.finished_at or r.created_at).timestamp()
            if age > self._limits.finished_ttl_seconds or len(finished) > self._limits.retain_finished:
                self._runs.pop(r.id, None)
                finished = [x for x in finished if x is not r]
