# 04 Communication

| Field | Value |
|---|---|
| Document ID | PAI-COM-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11. Source read for all packages below. Tests: `.venv/bin/python -m pytest tests/channels tests/transfer tests/task_events tests/server/test_terminal_api.py device/tests/test_terminal.py device/tests/test_transfer.py tests/executors tests/orchestration/test_builtin_executor_retry.py tests/integration/test_task_controls.py -q -p no:cacheprovider` -> **469 passed**; `device/tests/test_channels.py` -> 96 passed; `tests/task_events/test_task_events_jetstream.py` alone -> 5 passed (it starts a docker NATS container). Not run: `flutter test`, `node --test` (JS), the rest of the suite. |

## Responsibilities

How things talk: the in-process event bus (local queue, optional NATS), the one WebSocket each device holds to the backend and the frames on it, SSE streams
(chat reply, session status, per-user replayable task events), live log channels, the live terminal relay, the resumable file-transfer relay and push
notifications.

It does **not** own what devices are or how they are authorized ([03 Device management](../03_device_management/README.md)), how a capability is chosen and run
([01 Orchestration](../01_orchestration/README.md), [06 Executors](../06_executors/README.md)), or the security rules the relays rely on ([08 Security](../08_security/README.md)).

## Packages

| Package | Role | State |
|---|---|---|
| `packages/pai-bus/` (`pai_bus`) | standalone package: `EventBus`, `Event`, `EventBusConfig`; NATS as the optional extra `pai-bus[nats]` ([pai_bus_package.md](pai_bus_package.md)) | Implemented |
| `src/pai/event_bus/` | PAI's `EventType` names, per-user task event log (`task_log.py`, memory + JetStream) | Implemented |
| `src/pai/channels/` | Generic live channels + `log.tail/1`, JSON Schema, tickets, ring buffer. No README in the package (design: `design_docs/04_communication/channels_design.md`) | Implemented |
| `src/pai/protocol/` | **Empty** (only `__pycache__`, nothing tracked). The enums live in `src/pai/common/enums/device.py`, models in `src/pai/devices/models.py` | Dead directory |
| `src/pai/notifications/` | `PushService` (FCM), `PushTokenRepository`, `push_tokens` table; `NotificationFeed` + `NotificationRecorder` (per-user history, `notifications` table) | Push implemented, untested; feed implemented and tested |
| `src/pai/transfer/` | `TransferService`, built-ins, staging, `ArtifactStore` (+ README) | Implemented |
| `src/pai/terminal/` | `TerminalService` (+ README) | Implemented |
| `src/pai/api/routes/devices.py` (WS part), `channels.py`, `terminal.py`, `transfers.py`, `task_stream.py`, `tasks.py` (stream routes), `chat.py` (`/chat/stream`), `push_tokens.py` | Transport surfaces | Implemented |
| `device/src/pai_device/{channels,transfer,terminal.py}` | Device counterparts (read for protocol only) | Implemented |
| `frontend/lib/protocol/device_enums.dart` | Dart copy of the frame enums | Drifted from the backend |

## Documents

| Document | ID | Scope | Design status | Implementation |
|---|---|---|---|---|
| [websocket_architecture.md](websocket_architecture.md) | PAI-COM-001 | Device socket: auth, connect, dispatch, liveness; other WS endpoints | Approved (as built) | Implemented (loop untested); unauthenticated leftovers found |
| [event_bus.md](event_bus.md) | PAI-COM-002 | Queue, wildcards, handler isolation, NATS | Approved (as built) | Implemented (local); NATS Partially Implemented, untested |
| [message_protocol.md](message_protocol.md) | PAI-COM-003 | Frame catalogue, where defined, Python/Dart drift | Approved (as built) | Partially Implemented |
| [file_transfer_relay.md](file_transfer_relay.md) | PAI-COM-004 | Transfer broker, limits, device authorization | Approved (as built) | Verified (backend + Python device) |
| [channels_log_tail.md](channels_log_tail.md) | PAI-COM-005 | Channels control plane, state machine, `log.tail/1` | Approved (as built) | Verified (server + Python device) |
| [live_terminal.md](live_terminal.md) | PAI-COM-006 | Terminal relay, gates, what is recorded | Approved (as built) | Verified (server API + Python device) |
| [notifications.md](notifications.md) | PAI-COM-007 | FCM push, push tokens | Approved (as built) | Implemented (no tests) |
| [notification_feed.md](notification_feed.md) | PAI-COM-011 | Per-user notification history from bus events, read state, `notification` frames | Approved | Implemented (tests with fakes) |
| [sse_streaming.md](sse_streaming.md) | PAI-COM-008 | Chat SSE, session stream, per-user task event log | Approved (as built) | Verified |
| [channels_design.md](channels_design.md) | PAI-COM-009 | Long-form channels design (moved from `docs/`; its 'nothing implemented' line is stale) | Approved | Implemented, Verified (see channels_log_tail) |
| [channels_todo.md](channels_todo.md) | PAI-COM-010 | Channels work items (moved from `docs/`) | Approved plan | Feature Implemented |
| [pai_bus_package.md](pai_bus_package.md) | PAI-COM-012 | The event bus as the standalone `pai-bus` package; what stayed in PAI | Approved (as built) | Implemented (Verified) |

## Related ADRs

None yet. Candidates: one shared, versioned, schema-checked definition of the device socket frames (extending the channels approach); whether login JWTs may appear in
WebSocket query strings; keep or delete `src/pai/protocol/`.

## Claims in CLAUDE.md checked (summary; detail in each document)

| Claim | Verdict |
|---|---|
| Event bus: local queue + optional NATS | Confirmed (`event_bus/bus.py:82,107-153`, now `packages/pai-bus/src/pai_bus/bus.py`) |
| Transfer is resumable and checksummed; limits (1 GiB, 16 MiB, 5, 15/30 min); 0600 relay copy deleted at end | Confirmed (`transfer/service.py:25-31,432-453`); brief 0644 window on server-produced copies |
| Terminal is a WebSocket relay, never SSH; ticket single use 60 s; gates; session limits; nothing typed stored or logged | Confirmed (`terminal/service.py:31-36,69`; `routes/terminal.py:52-78`) |
| "The login token never goes in a URL" (terminal) | Confirmed for terminal and channels; **contradicted for the device, chat-status and voice sockets** which take `?token=<jwt>` (`devices.py:700`, `tasks.py:408`) |
| `POST /chat/stream` is SSE | Confirmed (`chat.py:405`) |
| Project layout lists `protocol/` | It exists but is empty |
| "`src/pai/channels/` (+ README)" (task brief) | No README exists there |

## Gaps and issues found (2026-12-11)

To be registered in [ISSUES.md](../ISSUES.md) by the index owner. Overlaps: ISS-0017/0018 (control ack, idempotency), ISS-0021 (403 vs 404 leak), ISS-0023/0024 (stale docstring, wire typos), ISS-0027 (terminal switch publishes no bus event).

| Type | Severity | Finding | Where |
|---|---|---|---|
| bug (vulnerability) | High | `WS /devices/ws/translate` and `/devices/ws/permissions` accept unauthenticated clients (`BaseHTTPMiddleware` skips WebSocket scopes); `translate` grows an in-memory buffer without bound (unauthenticated memory exhaustion); `permissions` writes client text to the log. No callers found | [websocket_architecture.md](websocket_architecture.md) |
| mismatch | Medium | Login JWT (7-day) in WebSocket query strings (device, chat-status, voice) while terminal/channels use tickets; the documented `uvicorn ... --reload` start has access logging on | [websocket_architecture.md](websocket_architecture.md) |
| bug | Medium | Dart app control handler uses `op`/`ok`; backend uses `operation`/`status`: cancel/pause never acked on the app (also in module 06) | [message_protocol.md](message_protocol.md) |
| bug | Medium | `EventBus` with NATS on appears to deliver every local event twice (publish + own `>` echo); JetStream subjects also match `>` (needs verification) | [event_bus.md](event_bus.md) |
| bug | Low | `EventBus.publish` awaits a bounded queue from a handler running on the single worker: possible deadlock at 1000 queued events (needs verification) | [event_bus.md](event_bus.md) |
| gap | Low | Push token upsert reassigns an existing token to the caller; unregister deletes by token only (needs a leaked token); no tests for push | [notifications.md](notifications.md) |
| gap | Low | Terminal sweeper loop has no exception guard; idle timer counts viewer input only | [live_terminal.md](live_terminal.md) |
| debt | Low | `src/pai/protocol/` empty; Dart header references `pai/protocol/enums.py`; `EventBusConfig` has six unread fields; `emit_and_wait` unused and echoes the request; wildcard docstring says one level but matches all depths; `sync_plugins_*` frames dead | [event_bus.md](event_bus.md), [message_protocol.md](message_protocol.md) |
| debt | Low | `put_chunk` does synchronous 16 MiB writes on the event loop and is not serialised per transfer; chunk body fully read before the size check without `Content-Length` | [file_transfer_relay.md](file_transfer_relay.md) |
| doc | Low | No README in `src/pai/channels/`; `terminal/service.py` docstring omits `terminal.ready` | [channels_log_tail.md](channels_log_tail.md) |

## What was NOT audited

`flutter test` and the Dart handlers' behaviour (code read only for the control and enum issues), the JS terminal client tests, `frontend/lib/transfer`/`terminal`/`notifications`, the Android native layer, voice/agent WebSockets, live runs against real devices, FCM, a NATS-enabled `EventBus` (no run with `nats_enabled: true`), the rest of `device_websocket`'s peers (`WebSocketDeviceConnection` internals, `DeviceManager` presence), admin-page terminal HTML/CSP, and `tests/leaks`. Per-user filtering of event payloads in `serialize_task` was not read.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Module audited; documents PAI-COM-001 to PAI-COM-008 written |
| 2026-12-22 | 1.1 | Added pai_bus_package.md (PAI-COM-012): the bus moved to `packages/pai-bus` |
