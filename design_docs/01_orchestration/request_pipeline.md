# Request Pipeline (TaskOrchestrator)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-001 |
| Title | Request pipeline: from a goal to a reply |
| Module | [01 Orchestration](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Implemented; partially Verified (see Deep audit); one High defect (F1) |
| Created / Updated | 2026-12-11 / 2026-12-29 |
| Version | 1.4 |
| Related | [capability_routing.md](capability_routing.md), [task_graph_design.md](dag_planner/task_graph_design.md), [task_lifecycle.md](execution_engine/task_lifecycle.md) |
| Implementation references | `src/pai/orchestration/orchestrator.py` (`TaskOrchestrator.run`, `_run`, `_execute_plan`, `execute_action`), `fast_route.py`, `commands.py`, `slash_commands.py`, `idempotency.py`, `pending_question.py`, `streaming.py`, `result_block.py` |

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
6. **Reply** (`reply_composer.py`, `ReplyComposer`): tool results are fitted into the reply prompt by `result_block.fit_json` (compact JSON, every list item keeps a place), then streamed through a `ReplySink`. A `chat.reply` the model wrote with an explicit `raw: false` and an `answer` is said directly (`_say_directly`, no model call) when every tool task succeeded; with a failed or skipped task, or `raw` missing/true in a plan with tools (`Planner._mark_reports_raw`), the reply is composed from the real results. Test: `tests/planning/test_device_choice_and_replan.py::test_an_explicit_raw_false_reply_survives_a_plan_with_tools`. It is streamed through a `ReplySink` after `StreamingSanitizer` (`streaming.py`). Memory is written through `MemoryManager` only.
7. **Direct actions** (`execute_action`): used by agents, slash commands and schedules; the orchestrator de-duplicates identical actions per request id with `action_idempotency_key` (`request_id:capability:sha256(params)[:16]`).

Idempotency of whole runs: `IdempotencyRegistry` / `IdempotencyKey` (`idempotency.py`), keyed by user and session from a header.

Concurrency/cost attribution: `CostTracker.current_user` is set by `TaskOrchestrator.run` so every LLM call is attributed to the user.

## 5. Interfaces

- Python: `TaskOrchestrator.run(user_id=..., ...)` returns a dict (same shape for commands and plans).
- HTTP: `POST /chat`, `POST /chat/stream` (SSE) in `src/pai/api/routes/`. Not audited here (see the API module when written).
- Events: `task_event_publisher.py` and `status_bridge.py` turn domain events (`task.started`, `plan.created`) into `chat.status` narrative.

## 6. Implementation status

Implemented. Verified by evidence: `tests/orchestration` (fast route, idempotency, slash commands, pending question, state snapshot, result block, built-in retry) all pass in the 2026-12-11 run (730 passed across the four module test folders).

`execution_context.py` was read in the deep audit (session caps `max_sessions_per_user` 200 / total 5000 evict least recently updated; `_active_tasks` has no caller outside the class). Still not audited: `status_bridge.py`, memory write paths inside `_store_interaction`.

## 7. Known limitations and technical debt

- `orchestrator.py` is 1710 lines with the reply prompt building inside it; hard to test pieces in isolation.
- No design doc yet for the chat reply prompt contract (versioned prompts live in `prompts/chat/reply`).
- The fast router is a heuristic; a misclassified ACT/CHAT is the only recovery (doubt = ACT).

## 8. Testing

`tests/orchestration/test_fast_route.py`, `test_idempotency.py`, `test_slash_commands.py`, `test_pending_question.py`, `test_state_snapshot.py`, `test_result_block.py`, `test_orchestrator_config_wiring.py`; integration in `tests/integration/`.

## Deep audit 2026-12-11

Evidence: 730 passed in `tests/orchestration tests/planning tests/tasks tests/scheduler` (2026-12-11). **Verified** (named tests assert it): slash commands, pending question, fast route, goal-level idempotency, `execute_action` same-key join, result-block fitting. **Not directly tested**: `_execute_plan` (tool tasks, then chat task last, status from failures, a DAG exception turned into failed result entries) and the end of `_run` (persist, memory spawn).

Read line by line, `_run`/`_execute_plan` behave as section 4 says, with these corrections:
- `execute_action` skips the approval gate for built-ins that ask first (`confirming_builtins` is read only in `TaskManager.run`). Agents, slash commands and the admin tester use `execute_action`; so `notes.delete` or `document.generate_*` called by an agent runs with no dialog. **High** (F1). Section 4 step 7 ("same security path") is true for plugin capabilities only.
- `Idempotency-Key` becomes `request_id`, so task keys `request_id:spec_id` ignore content: reusing a key after the registry's 600 s window with another goal joins the old tasks and reports their result (F9). Concurrent joins are not atomic (F8).
- A client-level timeout (`CHAT_TIMEOUT_SECONDS`) cancels the run and marks tasks cancelled but does not tell the device (F10).
- Slash command failures echo the raw exception to the user (F29); `TaskOrchestrator.get_status` returns coroutines (F26, no HTTP caller).
- The pending question is taken before planning; if planning then raises, the question is gone (read, minor).
- `ChatRequest` passes only `mode`, `device_id`, `attachments` as run context, so a client cannot widen the trusted `ScopeContext` through `metadata` (checked `api/routes/chat.py`, `ScopeContext.from_execution_context`).

Full list with reproductions: [deep_audit_findings.md](deep_audit_findings.md); test mapping: [test_traceability.md](test_traceability.md).

## 9. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document of existing behaviour | Design docs system |
| 2026-12-11 | 1.1 | Deep audit section, statuses updated | Deep audit second pass |
| 2026-12-11 | 1.2 | A `chat.reply` with explicit `raw: false` is said directly (no model call) when every tool succeeded; `Planner._mark_reports_raw` keeps it | A second model call after `schedule.create` for a reply the planner had already written (ISS-0217, #232) |
| 2026-12-22 | 1.3 | Test fix: `test_run_queues_a_message_behind_an_acting_goal` waits on events instead of a 40 ms wall-clock window | ISS-0396 |
| 2026-12-29 | 1.4 | The reply prompt lists what PAI can do as one line per family (`orchestration/abilities.py`, summaries from ISS-0452); every capability with its description only when the user asks about PAI's abilities. Measured with 175 capabilities on the local `Qwen/Qwen3-32B-AWQ`, uncached prompt, 3 runs each: 9,315 -> 1,809 prompt tokens, first word 6.5 s -> 1.2 s. Trace: `capability_detail` on `orchestrator.chat_reply` | ISS-0454 |

## A new message while an earlier goal of the session is running (ISS-0253)

- **Before:** nothing coordinated a session's messages: each `/chat` started its own run at once, concurrently, and a follow-up never changed the run already planning (it only reached the next one through chat history). For voice, where people correct themselves, that planned and could act on the half-finished goal.
- **Policy** `orchestrator.busy_session_policy` (`allow` = the old behaviour, the default; `amend`) and `busy_session_wait_seconds` (120). Code: `pai/orchestration/session_runs.py` (`SessionRuns`, no I/O), wired in `TaskOrchestrator.run`.
- **`amend`:** a message that arrives while the earlier goal of the same user+session is still being PLANNED (or is itself queued) replaces it: the earlier run's planner call is cancelled before anything is acted on, it returns `status: "superseded"` (the chat route stores no assistant turn for it, the stream ends with an empty message), and the new run plans both messages as `<earlier>\n\nThe user then added: <later>` (cumulative, capped at 4000 characters). A message that arrives while the earlier goal is already ACTING waits for it (status `queued`, "Waiting for your previous request to finish..."), at most `busy_session_wait_seconds`, then goes ahead concurrently as before; a third message replaces the waiting one. Slash commands and agent runs bypass it; other sessions and users are independent.
- **Not done:** merging into a run that already acts (the plan is not edited in flight), the app shows `queued` through its progress list (the message text), treats `superseded` as terminal and shows no bubble for it (`chat_screen.dart`, `models/chat.dart`; not compiled or tested here, no Flutter SDK on this machine). Tests: `tests/orchestration/test_session_runs.py`.
