# SSE Streaming and the Per-User Task Event Log

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-008 |
| Title | Server-sent events: chat reply stream, session task stream, per-user replayable task event log |
| Module | [04 Communication](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified (memory log, SSE framing and JetStream backend tests run 2026-12-11, section 5) |
| Owner | Communication |
| Created / Updated | 2026-12-11 / 2026-12-23 |
| Version | 1.0 |
| Related Documents | [event_bus.md](event_bus.md), [websocket_architecture.md](websocket_architecture.md), [01 task lifecycle](../01_orchestration/execution_engine/task_lifecycle.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/event_bus/task_log.py`, `src/pai/orchestration/task_event_publisher.py`, `src/pai/api/routes/task_stream.py`, `src/pai/api/routes/tasks.py:134-168,391-530`, `src/pai/api/routes/chat.py:373-500`, `src/pai/orchestration/streaming.py`, `src/pai/config/models/task_events.py` |

## 2. Problem Statement

The app must show a reply as it is generated and task progress as it happens, survive reconnects without polling or stale lists, and never show one user's events to another.

## 3. Goals and Non-Goals

### Goals
- Three streams with bounded memory; slow consumers lose events visibly (`gap`/`resync`), never silently.
- Exactly-once-ish resume for the per-user task stream through `Last-Event-ID`.

### Non-Goals
- Durable event history beyond the log's retention; replay for the chat reply stream or the session stream ("The bus is live-only", `task_stream.py:121`).

## 4. Current Implementation

### 4.1 Chat reply stream: `POST /chat/stream` (`chat.py:405`)

Runs the orchestrator with an `_SseHub` as `ReplySink` (lossless, unbounded queue: the producer is an LLM, the consumer a socket) and also forwards the request's `chat.status` bus events. Frames: `retry: 3000`, `event: <name>` / `data: <json>`, `: keep-alive` comments, final `done` carrying the text. A `step` frame `{task_id, capability, state, error}` is sent when each plan task starts (`running`) and finishes (`completed|failed|skipped`), forwarded from `dag.task_started|task_finished` for this request only; the web chat (`api/user/chat.html`, `stepsBox`) shows them, together with the `status` messages, as ONE collapsible status above the reply: the header is the current stage ("Understanding your request…", "Running schedule.create", later "Done · 1 step"), opened it lists every stage and step in order with a running / done / failed mark; steps still running when `done` arrives are settled from `done.tasks` (a step event can land after the stream closes). `dag.task_finished` now carries `capability`. The Flutter app does the same: `ChatStreamStep` parses the `step` frame, `RequestProgress` (`frontend/lib/chat/request_progress.dart`) keeps the ordered stages and steps of one request, tapping the status line (`ChatScreen._StatusLine`) opens a bottom sheet with the list (live while it runs), and a finished reply keeps a "Done · N steps" line above it that opens the same sheet (kept per message in memory for the session; reloaded history has none). Tests: `flutter test test/chat/request_progress_test.dart` (written without a Flutter SDK on the machine: not yet run). If the client disconnects (`is_disconnected` polled) the run is cancelled, which cancels the model stream and tasks. Replies go through `StreamingSanitizer` upstream of the sink (CLAUDE.md "never bypass"): tested in `tests/chat/test_chat_streaming.py` (not part of the recorded run; see section 5).

**Plan card data (2026-12-16, PAI-FE-011 boards).** Before any step of a DAG run starts, `/chat/stream` sends a `plan` frame `{steps: [{task_id, capability, title, device_id, device_name, depends_on}], stage}`, one per run (first plan, a later stage, a replacement plan with its `r<N>_` ids; the client merges them by `task_id`). It comes from `dag.started`, which now carries the run's steps (`DagPlanStep` in `planning/dag_models.py`). `step` frames gain `title`, `device_id` / `device_name` (the planned device when running, the one that ran it when finished) and `duration_ms` on finish (server wall time from start to end, approval wait included; null for skipped or reused steps). `title` is `TaskSpec.title`: the planner's step name on one line, at most 80 characters, or the capability id when the planner gave none. `device_name` comes from the caller's own devices, read once when the stream opens (bus handlers must not wait on the database); another user's or an unknown device gives null. `chat.*` and `plan.continue` steps are in neither frame. `GET /chat/sessions` rows carry `preview` (the newest message's first line, at most 100 characters, cut on a word; one query for the page, the caller's own sessions only) and message attachments carry `size` (bytes; null for messages stored before). Tests: `tests/planning/test_dag_plan_events.py`, `tests/chat/test_chat_streaming.py`, `tests/chat/test_chat_session_preview.py`, `tests/documents/test_chat_attachments.py`.

### 4.2 Session task stream (`task_stream.py`, `tasks.py:391-530`)

`WS /tasks/{session_id}/stream` (header or single-use `?ticket=`; the deprecated `?token=` only behind `allow_token_in_url`, ISS-0442; also carries confirmation requests) and `GET /tasks/{session_id}/events` (SSE) share `SessionEventStream`: it subscribes to `task.*` and `dag.*` on the event bus and keeps events whose payload `session_id` matches, in a bounded drop-oldest queue (100). Access rule (`check_stream_access`): an existing session of another user is refused (4403 / 403); a session that does not exist yet is allowed (the first POST creates it under the caller). SSE frames carry a per-connection `id:` that cannot be resumed; heartbeat comment every 15 s; the generator checks `should_stop` every second so shutdown ends streams promptly.

### 4.3 Per-user task event log (`GET /tasks/events`, `tasks.py:134`)

- `TaskEventPublisher` (`orchestration/task_event_publisher.py`) subscribes to `task.*`/`dag.*`, drops `task.stream` and `task.control_ack`, drops events with no `user_id` (counted `dropped_no_owner`), serialises task payloads exactly like the REST API (`serialize_task`) and appends to the owner's log only.
- `TaskEventLog` interface: `append`, `replay(user, after_seq)`, `subscribe`, `latest_seq`, `close`. Two backends chosen by `task_events.backend`:

| | `InMemoryTaskEventLog` (default) | `JetStreamTaskEventLog` (optional) |
|---|---|---|
| Bound | ring of `buffer_size` (1000) per user, `max_users` 10 000 LRU (users with a live subscriber are kept), optional `ttl_seconds`; subscriber queue 256 | JetStream file stream `PAI_TASK_EVENTS`, subject `pai.tasks.<user>`, `max_age` 24 h, `max_msgs_per_user` 1000 |
| `seq` | per user, strictly increasing, reset by a restart | the stream sequence: stable across restarts, not contiguous |
| Gap detection | `after_seq` older than the ring or newer than latest -> `gap` | each message carries `prev` (the user's previous seq); the first replayed event must have `prev == after`, else `gap` |
| Slow consumer | queue full -> drop everything queued, set `needs_resync` | JetStream consumer |

- `build_task_event_log` falls back to memory with a warning if JetStream is unreachable.
- Route: Bearer header only (a query token is refused, 401). `parse_resume_point`: `Last-Event-ID` wins over `?after=`; malformed = fresh. The generator subscribes BEFORE replaying (so nothing falls in between) and drops events with `seq <= sent`; frames: `retry: 3000`, optional replay, `ready {seq, replayed}`, live events with `id: <seq>`, `resync {seq, reason: history_unavailable|slow_consumer}`, `: keep-alive` every 15 s. Only the caller's own log is read.

### 4.4 Event names

`task.created|updated|started|dispatched|completed|failed|cancelled|paused|resumed|retrying|confirmation_requested|stream|control_ack`, `dag.started|completed|failed|task_started|task_finished`, `chat.delta|reply_done|status` (`event_bus/events.py`).

## 5. Status with evidence

Verified: `tests/task_events/` (5 files: SSE framing, per-user log, status bridge, confirmation socket route, JetStream) passed in `.venv/bin/python -m pytest tests/channels tests/transfer tests/task_events tests/server/test_terminal_api.py device/tests/test_terminal.py device/tests/test_transfer.py tests/executors tests/orchestration/test_builtin_executor_retry.py tests/integration/test_task_controls.py -q -p no:cacheprovider` -> 469 passed (2026-12-11, no skips reported). `test_task_events_jetstream.py` is guarded by a docker-image check; run alone with `-rs` it reported `5 passed` and no skip, i.e. it started a throwaway `nats:2.10-alpine` container (it is the only test in this audit that used an external service, and it cleaned up after itself). `tests/chat/test_chat_streaming.py` was not run here.

## 6. Claims in CLAUDE.md checked against the code

| CLAUDE.md says | Verdict |
|---|---|
| "`POST /chat/stream` is SSE" | Confirmed (`chat.py:405,494`) |
| "The orchestrator pushes sanitized text into a `ReplySink`" | Confirmed (`orchestration/streaming.py:17-23`, `_SseHub`) |
| "Never bypass `StreamingSanitizer`" | Not re-audited here (orchestrator/security) |

## 7. Known Limitations

1. The in-memory log is per process and resets on restart (clients get `resync`); with several backend instances only JetStream shares state.
2. `GET /tasks/{session_id}/events` and the WebSocket cannot resume; a reconnect misses events (by design, documented).
3. The login JWT travels in the query string for the session WebSocket (`tasks.py:408`); see [websocket_architecture.md](websocket_architecture.md) section 6/7.
4. Task payload `data` may contain parameters/results: the log stores whatever the bus event contained (`serialize_task`); sensitive masking applied in traces (`mask_parameters`) is not obviously applied here (needs verification of `tasks/serialization.py`).
5. JetStream `append` re-reads `latest_seq` per user on the first append after a restart, and `replay` waits up to 2 s per message; a stuck consumer can delay a reconnecting client by that long.

6. Session ids are not secrets and some have no chat-session row (`tester:<user_id>`, `schedule:<id>`), so the session ownership check alone is not enough: the session stream ALSO keeps only events whose `user_id` is the caller's and drops events without one (ISS-0435). Every `task.*` / `dag.*` publisher sets `user_id` (`Task.to_dict`, `DagEvent`, `TaskStreamEvent`, the confirmation and dispatch payloads); a new publisher that leaves it out is simply not shown on this stream.
7. Shutdown: every long-lived stream (session SSE `sse_events`, per-user `user_task_sse`, chat `/chat/stream`, admin `admin_sse`, agent SSE/WS pumps) waits for its next item through `pai.api.stream_stop.wait_or_stop`, which races the wait against `context.shutting_down`. Before ISS-0445 an IDLE stream only looked at the flag between waits, slept through the shutdown and was reported as a task still running (`Shutdown finished with problems ... still running: Task-NNN`). The session WebSocket already raced `flag.wait()`.

## 8. Tests

`tests/task_events/{test_task_events,test_task_sse,test_status_bridge_task_events,test_confirmation_socket_route,test_task_events_jetstream}.py`, `tests/chat/test_chat_streaming.py` (not run), `tests/voice/*` (voice stream, out of scope).

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
| 2026-12-11 | 1.1 | `/chat/stream` emits `step` frames; web chat shows an expandable step list | The web only showed one status line ("Understanding your request..."), never which tool or plugin ran. Test: `tests/chat/test_chat_streaming.py::test_sse_endpoint_streams_status_deltas_then_done` |
| 2026-12-11 | 1.2 | Web status is one expandable timeline; `ChatTaskResult.status` derived from `success` | Cards showed `unknown` for DAG results (no `status` key); header could stay on "Running". Test: `tests/chat/test_chat_streaming.py::test_task_cards_get_a_status_even_when_the_result_only_has_success` |
| 2026-12-11 | 1.3 | `StatusBridge` no longer turns `plan.created` into a `done` status | `plan.created` (published by the planner AND the orchestrator) only means a plan exists; the stream showed "Done" twice before any tool ran. The real end is the orchestrator's final status. Test: `tests/task_events/test_status_bridge_task_events.py::test_plan_created_does_not_announce_done` |
| 2026-12-11 | 1.4 | `TaskOrchestrator.run` publishes a final `failed` `chat.status` when a request raises; the web status log adds the stream's error line | A request that raised (empty plan, planner down) never reached the final status, so status followers had no end. Test: `tests/orchestration/test_run_failure_status.py` |
| 2026-12-12 | 1.5 | `/chat/stream` emits a `confirm` frame `{task_id, capability, reason, confirmation}` when a step of this chat (same user and session, asked for by this device) waits for approval; the web chat shows its own dialog (`api/user/approval-dialog.js`, `PAIDialogs.approval`, styles in `chat.html`) and answers with `POST /tasks/{id}/confirm` or `/deny`; session delete and rename use the same dialogs instead of `confirm()`/`prompt()` | The web only said "Approve it in the PAI app", so a risky step from the web chat could not be approved there. The dialog shows only the server's masked `parameters_summary` and the scopes the server allows (once / session / always), never offers "any parameters" when `required_binding_keys` is set (shell), defaults focus to Deny, Esc = Deny. Voice chat has no dialog yet (spoken approval stays refused). Tests: `tests/server/test_web_approval_dialog.py`, `node --test tests/admin/js/approval_dialog.test.mjs` |
| 2026-12-12 | 1.6 | `TaskManager` publishes `task.confirmation_resolved` {task_id, user_id, session_id, outcome approved|denied} when a prompt is answered (approve, or deny/cancel); `/chat/stream` forwards it as `confirm_done` and the page closes the dialog if it is for that task. Voice: `VoiceSession(event_bus=...)` subscribes to the requested/resolved events (same user + conversation + requesting device) and sends `approval.requested` / `approval.resolved` on `/voice/stream`; the page opens the same dialog. | Closes the two open points of 1.5: voice had no dialog, and a prompt answered on another device stayed open. The answer is still a click on the page (`/tasks/{id}/confirm`): the voice package has no approve path and a spoken "yes" is ordinary text (`Origin.VOICE`). The frame carries only the masked summary. The assistant does not speak a line about it yet. Tests: `tests/voice/test_approval_prompt.py`, `tests/tasks/test_confirm_trace.py::test_answering_announces_that_the_prompt_is_resolved_so_other_screens_close_it` |
| 2026-12-16 | 1.7 | `plan` frame with every step's title and device before the run; `step` frames add title, device and duration; sessions list `preview`; attachment `size`; `chat.*` / `plan.continue` steps hidden from the frames | The app's plan card (mockup boards) lists pending steps with human titles, devices and run times, and the chat list shows the last message. Tests: `tests/planning/test_dag_plan_events.py`, `tests/chat/test_chat_session_preview.py` |
| 2026-12-23 | 1.8 | `SessionEventStream` takes the caller's `user_id` and drops every event that is not theirs (or has no owner); `POST /devices/{id}/invoke`, `/authorize/preflight` and `POST /agents` answer 403 for a `session_id` that is another user's chat session (`task_stream.session_owned_by_other`, also used by `check_stream_access`) | ISS-0435: a signed-in user could read another user's task parameters and results by naming a session id without a chat row (`tester:<user_id>`, `schedule:<id>`), and push their own task events into another user's session. Tests: `tests/task_events/test_task_sse.py`, `tests/consent/test_routes.py::test_tester_and_preflight_refuse_another_users_session_id`, `tests/agent/test_agent_api.py::test_start_refuses_another_users_session_id` |
| 2026-12-23 | 1.9 | `pai.api.stream_stop.wait_or_stop` races a stream's wait against the shutdown event; `sse_events` / `user_task_sse` / `admin_sse` take `stop: asyncio.Event` (was the `should_stop` callable), and the chat stream and agent SSE/WS pumps use the same helper | ISS-0445: an idle stream open at shutdown was left running (shutdown report not clean). Tests: `tests/leaks/test_shutdown_real_app.py` (an idle stream next to the busy one), `tests/task_events/test_task_sse.py` (`wait_or_stop`, idle session and admin streams end within 0.5 s of stop) |
