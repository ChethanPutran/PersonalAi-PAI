"""
Execution context for a single orchestration request.

The context is intentionally request-scoped. It carries user/session
information through planning, authorization, task creation and execution.

`ContextManager` also owns the session registry that backs the `/sessions`,
`/status`, `/clear`, `/exit`, and `/new` chat commands.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pai.common.enums.permission import Origin
from pai.common.manager import Manager
from pai.planning.step_repair import RepairBudget


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class ExecutionContext:
    user_id: str
    session_id: str

    request_id: str = field(default_factory=lambda: str(uuid4()))

    agent_id: str | None = None
    source_device_id: str | None = None
    origin: Origin | None = None
    # Set ONLY by trusted server code (never from user/LLM input): this run is already
    # approved (e.g. a scheduled action under a valid standing consent). It resolves
    # APPROVAL_REQUIRED, never DENY.
    pre_approved: bool = False
    # Set ONLY by trusted server code: ``pre_approved`` is an admin's convenience (the plugin tester), not a standing
    # consent. It then never covers a HIGH/CRITICAL or parameter-bound action (`security.risk.pre_approval`, ISS-0438):
    # `TaskManager.run` drops the pre-approval for those once the capability is resolved, so they ask like any other.
    admin_pre_approval: bool = False
    # Set ONLY by trusted server code: the request is an offer the user accepted (PAI-AGT-008). Its words hold names
    # others may have written, so no remembered or advance approval answers for a step.
    from_suggestion: bool = False

    goal: str | None = None

    # Staged planning (`plan.continue`): every stage of one request shares `request_id`, and the planner numbers
    # its tasks task_1.. again in each plan. The stage keeps their runtime tasks apart (see `task_key`).
    stage: int = 1

    # Set ONLY by trusted server code (`prepare_resume`): plan step id -> the runtime task that an earlier run of this
    # goal already owns (recovery re-queued it after a restart, or it finished, or it was refused as not re-sendable).
    # `TaskManager.run` joins that task instead of sending the step again under this run's new idempotency key.
    adopted_tasks: dict[str, str] = field(default_factory=dict)

    # Looking around after a failure (PAI-ORCH-038) happens once per request, whatever stage it fails in.
    explored: bool = False
    # What step repair (PAI-ORCH-039) has left for this request, shared by its stages.
    repair_budget: RepairBudget | None = None

    conversation_history: list[dict[str, Any]] = field(default_factory=list)
    user_preferences: dict[str, Any] = field(default_factory=dict)

    metadata: dict[str, Any] = field(default_factory=dict)

    created_at: datetime = field(default_factory=utcnow)

    # Device and execution parameters
    device_id: str | None = None
    executor_id: str | None = None
    plugins: list[str] | None = None

    source: str | None = None
    priority: int = 0
    timeout: float = 30.0
    max_retries: int = 3

    @property
    def task_key_prefix(self) -> str:
        """Prefix of the idempotency key of every runtime task of this request and stage. Stage 1 keeps the
        original `<request_id>:` form, so tasks created before staging existed (and recovered ones) still match."""
        return f"{self.request_id}:" if self.stage <= 1 else f"{self.request_id}:s{self.stage}:"

    def task_key(self, spec_id: str) -> str:
        """The idempotency key of one planned task: one (request, stage, plan task) maps to one runtime task."""
        return f"{self.task_key_prefix}{spec_id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "agent_id": self.agent_id,
            "source_device_id": self.source_device_id,
            "goal": self.goal,
            "conversation_history": self.conversation_history,
            "user_preferences": self.user_preferences,
            "metadata": self.metadata,
            "created_at": self.created_at.isoformat(),
            "device_id": self.device_id,
            "executor_id": self.executor_id,
            "plugins": self.plugins,
            "source": self.source,
            "priority": self.priority,
            "timeout": self.timeout,
            "max_retries": self.max_retries,
        }


# ---------------------------------------------------------------------------
# Session record shape
# ---------------------------------------------------------------------------
#
# Every entry in `_sessions` is a plain dict with this shape:
#
#     {
#       "session_id":    str,
#       "user_id":       str,
#       "name":          str,           # "" if unnamed
#       "created_at":    ISO-8601 str,
#       "updated_at":    ISO-8601 str,
#       "ended":         bool,          # set by /exit
#       "message_count": int,           # number of completed turns
#       "history":       List[turn],    # {timestamp, user, assistant}
#     }
#
# Storing dicts (rather than another dataclass) keeps the JSON encoding for
# `/status` and `/sessions` trivial and matches how `record_interaction`
# already shaped history entries.


class ContextManager(Manager):
    """
    Maintains user-scoped preferences and per-session conversation state.

    A *session* is a distinct conversation belonging to a user. Sessions are
    created lazily (via `create_context`, or the first `record_interaction`)
    and are managed through the methods that back the slash commands:

        list_sessions / get_sessions     → /sessions
        get_session_info / get_session   → /status
        clear_session / clear_conversation → /clear
        end_session / close_session      → /exit
        delete_session                   → full removal (unused today but
                                           provided as a destructive fallback)
        create_context(..., new=True)    → /new

    Concurrency: every mutating method takes `self._lock`.
    """

    name = "context_manager"

    def __init__(
        self,
        max_history: int = 50,
        *,
        max_sessions_per_user: int = 200,
        max_sessions_total: int = 5000,
    ) -> None:
        super().__init__(event_bus=None)

        self.max_history = max_history
        # In-memory session records are a cache (chat history is persisted in the database and a
        # session id seen again is simply re-created), so they are capped: without a cap a client
        # that opens a new session per request grows this forever.
        self.max_sessions_per_user = max_sessions_per_user
        self.max_sessions_total = max_sessions_total

        # Per-user preferences (unchanged from the original implementation)
        self._preferences: dict[str, dict[str, Any]] = {}

        # session_id → session record (see shape above)
        self._session_registry: dict[str, dict[str, Any]] = {}

        # user_id → [session_id, ...] in creation order
        self._user_sessions: dict[str, list[str]] = {}

        # user_id → most recently used session_id
        self._current_session: dict[str, str] = {}

        self._active_tasks: dict[str, dict[str, Any]] = {}

        self._lock = asyncio.Lock()

    async def on_initialize(self) -> None:
        return None

    async def _on_shutdown(self) -> None:
        async with self._lock:
            self._session_registry.clear()
            self._user_sessions.clear()
            self._current_session.clear()
            self._preferences.clear()
            self._active_tasks.clear()

    # =================================================================
    # Internal helpers — callers must hold self._lock
    # =================================================================

    def _new_session_record(self, user_id: str, name: str | None) -> dict[str, Any]:
        now = utcnow().isoformat()
        return {
            "session_id": f"session-{uuid4()}",
            "user_id": user_id,
            "name": name or "",
            "created_at": now,
            "updated_at": now,
            "ended": False,
            "message_count": 0,
            "history": [],
        }

    def _drop_session_locked(self, sid: str) -> None:
        record = self._session_registry.pop(sid, None)
        if record is None:
            return
        uid = record.get("user_id")
        sessions = self._user_sessions.get(uid, [])
        if sid in sessions:
            sessions.remove(sid)
        if not sessions:
            self._user_sessions.pop(uid, None)
        if self._current_session.get(uid) == sid:
            if sessions:
                self._current_session[uid] = sessions[-1]
            else:
                self._current_session.pop(uid, None)

    def _evict_sessions_locked(self, user_id: str, keep: str) -> None:
        """Drop the least-recently-updated sessions beyond the caps (never ``keep``)."""

        def oldest(ids: Iterable[str]) -> list[str]:
            return sorted(
                (i for i in ids if i != keep), key=lambda i: self._session_registry[i].get("updated_at") or ""
            )

        mine = list(self._user_sessions.get(user_id, []))
        for sid in oldest(mine)[: max(0, len(mine) - self.max_sessions_per_user)]:
            self._drop_session_locked(sid)
        over = len(self._session_registry) - self.max_sessions_total
        if over > 0:
            for sid in oldest(list(self._session_registry))[:over]:
                self._drop_session_locked(sid)

    def _ensure_session_locked(
        self,
        user_id: str,
        session_id: str | None,
        *,
        name: str | None = None,
    ) -> str:
        """
        Return a session id, creating and registering the session if needed.

        - `session_id is None` → always creates a fresh session.
        - `session_id` exists  → returns it (raises PermissionError if it
                                 belongs to a different user).
        - `session_id` is new  → creates one with that exact id, so a client
                                 that reconnects after a backend restart can
                                 keep using the same id.

        The `_user_sessions` index and `_current_session` pointer are kept
        in sync, so callers never touch `_sessions` directly.
        """
        if session_id is None:
            record = self._new_session_record(user_id, name)
            sid = record["session_id"]
            self._session_registry[sid] = record
            self._user_sessions.setdefault(user_id, []).append(sid)
            self._current_session[user_id] = sid
            self._evict_sessions_locked(user_id, keep=sid)
            return sid

        record = self._session_registry.get(session_id)
        if record is None:
            record = self._new_session_record(user_id, name)
            record["session_id"] = session_id
            self._session_registry[session_id] = record
            self._user_sessions.setdefault(user_id, []).append(session_id)
            self._current_session[user_id] = session_id
            self._evict_sessions_locked(user_id, keep=session_id)
            return session_id

        if record["user_id"] != user_id:
            raise PermissionError(f"Session {session_id} belongs to another user")
        if name and not record["name"]:
            record["name"] = name
        self._current_session[user_id] = session_id
        return session_id

    def _resolve_session_locked(
        self,
        user_id: str,
        session_id: str | None,
    ) -> str | None:
        """
        Resolve a session id for read/write operations.

        - If `session_id` is given and exists for this user → return it.
        - If `session_id` is given but missing → return None (caller decides).
        - If `session_id` is None → fall back to the user's current session.
        """
        if session_id is not None:
            record = self._session_registry.get(session_id)
            if record is None or record["user_id"] != user_id:
                return None
            return session_id
        current = self._current_session.get(user_id)
        if current is None:
            return None
        return current if current in self._session_registry else None

    # =================================================================
    # Public: context creation & interaction recording
    # =================================================================

    async def create_context(
        self,
        user_id: str,
        session_id: str | None = None,
        *,
        agent_id: str | None = None,
        source_device_id: str | None = None,
        goal: str | None = None,
        metadata: dict[str, Any] | None = None,
        new: bool = False,
    ) -> ExecutionContext:
        """
        Create or resume an `ExecutionContext`.

        Semantics:
          - `session_id` given         → resume that session (create if
                                         missing so reconnects work).
          - `session_id=None, new=True` → always start a fresh session
                                         (this is what `/new` uses).
          - `session_id=None, new=False` → resume the caller's current
                                         session if one exists, else create
                                         a new one. This keeps chat
                                         continuity for callers that don't
                                         pass a session id.
        """
        async with self._lock:
            name = (metadata or {}).get("name") if metadata else None

            if new and session_id is not None:
                raise ValueError("create_context: pass either `session_id` or `new=True`, not both")

            if new:
                sid = self._ensure_session_locked(user_id, None, name=name)
            elif session_id is not None:
                sid = self._ensure_session_locked(user_id, session_id, name=name)
            else:
                current = self._current_session.get(user_id)
                if current is not None and current in self._session_registry:
                    sid = current
                    if name and not self._session_registry[sid]["name"]:
                        self._session_registry[sid]["name"] = name
                else:
                    sid = self._ensure_session_locked(user_id, None, name=name)

            record = self._session_registry[sid]
            history = list(record["history"])[-self.max_history :]

            return ExecutionContext(
                user_id=user_id,
                session_id=sid,
                agent_id=agent_id,
                source_device_id=source_device_id,
                goal=goal,
                conversation_history=history,
                user_preferences=dict(self._preferences.get(user_id, {})),
                metadata=metadata or {},
            )

    async def record_interaction(
        self,
        user_id: str,
        user_message: str,
        response: dict[str, Any],
        *,
        session_id: str | None = None,
    ) -> None:
        """
        Append a completed turn to a session's history.

        If `session_id` is omitted, writes to the caller's current session
        (which `create_context` set earlier in the request). If no current
        session exists, a fresh one is created so the interaction is never
        silently dropped.

        The orchestrator should pass `session_id=execution_context.session_id`
        explicitly to avoid the current-session fallback (which is only
        correct when one request per user is in flight).
        """
        async with self._lock:
            if session_id is not None:
                sid = self._ensure_session_locked(user_id, session_id)
            else:
                current = self._current_session.get(user_id)
                if current is not None and current in self._session_registry:
                    sid = current
                else:
                    sid = self._ensure_session_locked(user_id, None)

            record = self._session_registry[sid]
            record["history"].append(
                {
                    "timestamp": utcnow().isoformat(),
                    "user": user_message,
                    "assistant": response,
                }
            )
            record["message_count"] = len(record["history"])
            record["updated_at"] = utcnow().isoformat()

            if len(record["history"]) > self.max_history:
                del record["history"][: -self.max_history]

            self._current_session[user_id] = sid

    async def update_preferences(
        self,
        user_id: str,
        preferences: dict[str, Any],
    ) -> None:
        async with self._lock:
            self._preferences.setdefault(user_id, {}).update(preferences)

    # =================================================================
    # Session management (backs the slash commands)
    # =================================================================

    async def list_sessions(
        self,
        user_id: str,
        *,
        include_ended: bool = False,
    ) -> list[dict[str, Any]]:
        """
        Return the user's sessions, newest first.

        Each item is a shallow dict (no history) with:
            session_id, name, created_at, updated_at, message_count, ended

        Ended sessions are hidden by default — `/sessions` shows only the
        live ones. Pass `include_ended=True` to see them anyway.
        """
        async with self._lock:
            out: list[dict[str, Any]] = []
            for sid in reversed(self._user_sessions.get(user_id, [])):
                record = self._session_registry.get(sid)
                if record is None:
                    continue
                if not include_ended and record["ended"]:
                    continue
                out.append(
                    {
                        "session_id": record["session_id"],
                        "name": record["name"],
                        "created_at": record["created_at"],
                        "updated_at": record["updated_at"],
                        "message_count": record["message_count"],
                        "ended": record["ended"],
                    }
                )
            return out

    async def get_sessions(
        self,
        user_id: str,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Alias for `list_sessions` (kept because `_call_first_available`
        tries both names)."""
        return await self.list_sessions(user_id, **kwargs)

    async def get_session_info(
        self,
        user_id: str,
        session_id: str | None = None,
        *,
        include_history: bool = False,
    ) -> dict[str, Any]:
        """
        Return metadata for a single session.

        If `session_id` is omitted, uses the caller's current session.
        Raises KeyError if no such session exists, PermissionError if it
        belongs to a different user.
        """
        async with self._lock:
            sid = self._resolve_session_locked(user_id, session_id)
            if sid is None:
                raise KeyError(f"No session found for user {user_id!r}" + (f" (id={session_id})" if session_id else ""))
            record = self._session_registry[sid]
            info: dict[str, Any] = {
                "session_id": record["session_id"],
                "user_id": record["user_id"],
                "name": record["name"],
                "created_at": record["created_at"],
                "updated_at": record["updated_at"],
                "message_count": record["message_count"],
                "ended": record["ended"],
            }
            if include_history:
                info["history"] = list(record["history"])
            return info

    async def get_session(
        self,
        user_id: str,
        session_id: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return await self.get_session_info(user_id, session_id, **kwargs)

    async def session_info(
        self,
        user_id: str,
        session_id: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return await self.get_session_info(user_id, session_id, **kwargs)

    async def clear_session(
        self,
        user_id: str,
        session_id: str | None = None,
    ) -> int:
        """
        Clear the session's conversation history.

        Returns the number of turns removed. The session itself stays open
        and remains the caller's current session. Use `delete_session` to
        remove the session entirely.
        """
        async with self._lock:
            sid = self._resolve_session_locked(user_id, session_id)
            if sid is None:
                raise KeyError(f"No session found for user {user_id!r}" + (f" (id={session_id})" if session_id else ""))
            record = self._session_registry[sid]
            n = len(record["history"])
            record["history"].clear()
            record["message_count"] = 0
            record["updated_at"] = utcnow().isoformat()
            return n

    async def clear_conversation(
        self,
        user_id: str,
        session_id: str | None = None,
    ) -> int:
        return await self.clear_session(user_id, session_id)

    async def delete_session(
        self,
        user_id: str,
        session_id: str | None = None,
    ) -> bool:
        """
        Remove a session entirely.

        Returns True if the session existed and was removed, False if it
        didn't exist. Raises PermissionError if the session belongs to a
        different user (so this can't be used to probe other users' ids).
        """
        async with self._lock:
            sid = self._resolve_session_locked(user_id, session_id)
            if sid is None:
                return False
            record = self._session_registry.pop(sid)
            if record["user_id"] != user_id:
                self._session_registry[sid] = record  # restore
                raise PermissionError(f"Session {sid} belongs to another user")

            user_list = self._user_sessions.get(user_id, [])
            if sid in user_list:
                user_list.remove(sid)

            if self._current_session.get(user_id) == sid:
                # Fall back to the most recent remaining session, if any
                if user_list:
                    self._current_session[user_id] = user_list[-1]
                else:
                    self._current_session.pop(user_id, None)
            return True

    async def end_session(
        self,
        user_id: str,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Mark a session as ended.

        History is preserved but `list_sessions` hides it by default. The
        current-session pointer moves to any other active session the user
        has, or is cleared if none remain.

        Note: we deliberately do **not** reject later `create_context` calls
        that pass an ended `session_id` — resuming a soft-closed session is
        more forgiving than erroring, and `/status` still reports
        `ended: true` so the state is honest.
        """
        async with self._lock:
            sid = self._resolve_session_locked(user_id, session_id)
            if sid is None:
                raise KeyError(f"No session found for user {user_id!r}" + (f" (id={session_id})" if session_id else ""))
            record = self._session_registry[sid]
            record["ended"] = True
            record["updated_at"] = utcnow().isoformat()

            if self._current_session.get(user_id) == sid:
                remaining = [
                    s
                    for s in self._user_sessions.get(user_id, [])
                    if s != sid and s in self._session_registry and not self._session_registry[s]["ended"]
                ]
                if remaining:
                    self._current_session[user_id] = remaining[-1]
                else:
                    self._current_session.pop(user_id, None)

            return {
                "session_id": sid,
                "ended": True,
                "ended_at": record["updated_at"],
                "message_count": record["message_count"],
            }

    async def close_session(
        self,
        user_id: str,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        return await self.end_session(user_id, session_id)

    async def get_current_session_id(self, user_id: str) -> str | None:
        """Convenience accessor for callers that need to know which session
        a user's next message would land in."""
        async with self._lock:
            sid = self._current_session.get(user_id)
            return sid if sid in self._session_registry else None

    # =================================================================
    # Active task tracking (unchanged)
    # =================================================================

    async def register_active_task(
        self,
        task_id: str,
        context: ExecutionContext,
    ) -> None:
        async with self._lock:
            self._active_tasks[task_id] = {
                "task_id": task_id,
                "request_id": context.request_id,
                "user_id": context.user_id,
                "session_id": context.session_id,
                "started_at": utcnow().isoformat(),
            }

    async def complete_task(self, task_id: str) -> None:
        async with self._lock:
            self._active_tasks.pop(task_id, None)

    async def get_active_tasks(self) -> dict[str, dict[str, Any]]:
        async with self._lock:
            return dict(self._active_tasks)
