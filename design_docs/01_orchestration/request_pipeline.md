# Request Pipeline (TaskOrchestrator)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-001 |
| Title | Request pipeline: from a goal to a reply |
| Module | [01 Orchestration](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Implemented |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [capability_routing.md](capability_routing.md), [task_graph_design.md](dag_planner/task_graph_design.md), [task_lifecycle.md](execution_engine/task_lifecycle.md) |
| Implementation references | `src/pai/orchestration/orchestrator.py` (`TaskOrchestrator.run`, `_run`, `_execute_plan`, `_chat_reply`, `execute_action`), `fast_route.py`, `commands.py`, `slash_commands.py`, `idempotency.py`, `pending_question.py`, `streaming.py`, `result_block.py` |

## 2. Problem statement

One entry point must accept text or voice goals from any device and produce a reply, without the caller knowing whether the
answer is plain chat, one action or a multi-step plan, or which device runs it.

## 3. Goals and non-goals

Goals: one hub that owns context, planning, execution and reply; low latency for plain conversation; the same security path for
chat, agents and schedules. Non-goals: running capabilities (executors), deciding permissions (security).

## 4. Current implementation

Flow of `TaskOrchestrator._run` (verified by reading the source; line numbers will drift):

1. **Slash commands** (`_handle_command`): text starting with `/` and a known name is answered directly, no planner, no LLM.
   One command registry (`commands.py`); data commands in `slash_commands.py` each map to one built-in capability and still run
   through `execute_action`.
2. **Pending question**: if the assistant asked a question (`chat.ask`), the next message is the answer and resumes it
   (`pending_question.py`, per user and session).
3. **Fast route** (`fast_route.py`, `orchestrator.fast_chat_path`, default on): rules first (small talk = CHAT, any action wording
   = ACT), at most one small classifier call with a hard timeout (default 2.5 s); doubt or failure = ACT. CHAT skips the planner
   LLM call (`Planner.chat_only_plan`).
4. **Planning**: `Planner` -> `GoalDecomposer` -> `PlanVerifier`. See [task_graph_design.md](dag_planner/task_graph_design.md).
5. **Execution** (`_execute_plan`): `DAGScheduler` runs the tasks through `TaskManager`. See [dependency_resolution.md](dag_planner/dependency_resolution.md).
6. **Reply** (`_chat_reply`): tool results are fitted into the reply prompt by `result_block.fit_json` (compact JSON, every list item keeps a place), then streamed through a `ReplySink` after `StreamingSanitizer` (`streaming.py`). Memory is written through `MemoryManager` only.
7. **Direct actions** (`execute_action`): used by agents, slash commands and schedules; the orchestrator de-duplicates identical actions per request id with `action_idempotency_key` (`request_id:capability:sha256(params)[:16]`).

Idempotency of whole runs: `IdempotencyRegistry` / `IdempotencyKey` (`idempotency.py`), keyed by user and session from a header.

Concurrency/cost attribution: `CostTracker.current_user` is set by `TaskOrchestrator.run` so every LLM call is attributed to the user.

## 5. Interfaces

- Python: `TaskOrchestrator.run(user_id=..., ...)` returns a dict (same shape for commands and plans).
- HTTP: `POST /chat`, `POST /chat/stream` (SSE) in `src/pai/api/routes/`. Not audited here (see the API module when written).
- Events: `task_event_publisher.py` and `status_bridge.py` turn domain events (`task.started`, `plan.created`) into `chat.status` narrative.

## 6. Implementation status

Implemented. Verified by evidence: `tests/orchestration` (fast route, idempotency, slash commands, pending question, state snapshot, result block, built-in retry) all pass in the 2026-12-11 run (730 passed across the four module test folders).

Not audited in depth: `execution_context.py` (`ContextManager`, session store with eviction), `status_bridge.py`, memory write paths inside `_store_interaction`.

## 7. Known limitations and technical debt

- `orchestrator.py` is 1710 lines with the reply prompt building inside it; hard to test pieces in isolation.
- No design doc yet for the chat reply prompt contract (versioned prompts live in `prompts/chat/reply`).
- The fast router is a heuristic; a misclassified ACT/CHAT is the only recovery (doubt = ACT).

## 8. Testing

`tests/orchestration/test_fast_route.py`, `test_idempotency.py`, `test_slash_commands.py`, `test_pending_question.py`, `test_state_snapshot.py`, `test_result_block.py`, `test_orchestrator_config_wiring.py`; integration in `tests/integration/`.

## 9. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document of existing behaviour | Design docs system |
