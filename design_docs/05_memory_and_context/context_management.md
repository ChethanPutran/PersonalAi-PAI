# Context Management (sessions and execution context)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-002 |
| Title | ContextManager: sessions, conversation history and `ExecutionContext` |
| Module | [05 Memory and context](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (read; exercised through orchestrator and command tests, not by a dedicated test file) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [memory_architecture.md](memory_architecture.md), [recall_for_prompts.md](recall_for_prompts.md); [request pipeline](../01_orchestration/request_pipeline.md) |
| Implementation references | `src/pai/orchestration/execution_context.py` (`ExecutionContext`, `ContextManager`), `orchestration/commands.py` (`/new`, `/clear`, `/sessions`, `/status`, `/exit`), `orchestrator.py:312,449,663,1312`, `app_context.py:124`, `config/models/context.py` |

## 2. Problem

A request needs an identity (user, session, request id), the recent conversation, and per-user hints, and chat commands need
to list, clear, end and start sessions. This working context is distinct from long-term memory.

## 3. Current implementation

- `ExecutionContext` (dataclass, `execution_context.py:27`): `user_id`, `session_id`, a fresh uuid `request_id`, `origin`, `source_device_id`, `pre_approved` (set only by trusted server code, e.g. a scheduled action under standing consent), `conversation_history`, `user_preferences`, device/executor hints, `timeout`, `max_retries`.
- `ContextManager` (`:104`) is an in-process, lock-guarded cache: `_session_registry` (session id -> record with `history`, `name`, `message_count`, timestamps), `_user_sessions` (creation order), `_current_session`, `_preferences`, `_active_tasks`. It is created in `app_context.py:124` with `max_history = config.context.max_history` (default **10** turns per session; the constructor default 50 is not what runs).
- `create_context(user_id, session_id=None, new=False)`: a given id resumes it, or creates it with that exact id (so a client reconnecting after a restart keeps its id); `new=True` always starts a session (`/new`); neither resumes the user's current session. Both together raise `ValueError`.
- Isolation: a session id owned by another user raises `PermissionError` (`:252`); `_resolve_session_locked` treats another user's id as not found. Caps: 200 sessions per user, 5000 total, least recently updated evicted (never the one in use) (`:200-211`), because the records are a cache (chat history is persisted in the database).
- `record_interaction` appends `{timestamp, user, assistant}` to the session (the orchestrator passes the full result dict as `assistant`, `orchestrator.py:663`) and trims to `max_history`.
- Slash commands call `list_sessions`, `get_session_info`, `clear_session` (clears history only, session stays), `end_session`, `create_context(new=True)`; the command layer tolerates several method names (`commands.py:142-197`).
- `_preferences`/`update_preferences`: nothing outside the file calls `update_preferences`; the planner reads `context.user_preferences` (timezone, profile block) which the orchestrator fills per request from the user profile (`orchestrator.py:931-934`). They are NOT the long-term memory preferences.
- `_on_shutdown` clears everything. A restart loses sessions; the database chat history is the durable copy.

How the orchestrator uses the two systems: `ContextManager` supplies identity and short history for the planner prompt; `MemoryManager.recall_for_prompt` adds long-term context ([recall_for_prompts.md](recall_for_prompts.md)); after the reply `record_interaction` (context) and `store_interaction` (memory, fire-and-forget) both run.

## 4. Status with evidence

Implemented. Source read in full for the API surface and isolation; behaviour is covered indirectly by orchestrator and command tests (`tests/orchestration`, not re-run in this pass). Not Verified by a dedicated suite.

## 5. Known limitations

- `ContextManager.on_initialize` (`:156`) is named without the underscore, but `Manager` calls `_on_initialize` (`common/manager.py:101`); it is a no-op either way, so nothing breaks.
- Session ownership is also checked first by the chat route against the database (`api/routes/chat.py:243-250`, 403 `Session not owned by user`), so the `PermissionError` in `ContextManager` is a second line of defense on that path.
- `/clear` clears only `ContextManager` history: short-term memory, episodic and vector memories of that session remain (`MemoryManager.clear_session` has no caller).
- `record_interaction` keeps the whole raw result dict in process memory for up to `max_history` turns per session.
- `delete_session` is "unused today" per its docstring; the five alias methods (`get_sessions`, `get_session`, `session_info`, `close_session`, `clear_conversation`) exist only for a name-probing caller.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Replaced the placeholder with an audited design | Design docs system |
