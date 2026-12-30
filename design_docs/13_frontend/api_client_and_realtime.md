# API Client and Realtime Channels

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-002 |
| Title | API Client and Realtime Channels |
| Module | [13 Frontend](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (task/device tests run: 2 golden failures, see section 7) |
| Owner | Frontend |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [README](README.md) |
| Related ADRs | none yet |
| Implementation References | `lib/core/api/api_client.dart`, `lib/chat/sse_client.dart`, `lib/chat/chat_service.dart`, `lib/tasks/task_event_stream.dart`, `lib/tasks/task_events.dart`, `lib/device/device_connection_service.dart`, `lib/device/connection_liveness.dart`, `lib/terminal/terminal_session.dart` |

## 2. Problem Statement

The app talks to the backend over REST, SSE and WebSocket. Each transport has different reconnect and auth rules; this
records them.

## 3. Current Implementation

### 3.1 REST: `ApiClient`

- Caller passes the path AFTER `/api/v1`; the client prepends `baseUrl` + `apiPrefix` and logs a warning for a doubled prefix (`api_client.dart:67-78`).
- Headers (`_headers`, `api_client.dart:97-112`): JSON content type, `Authorization: Bearer <token>` when signed in, and **`X-PAI-Device-Id` (`sourceDeviceHeader`, `:26`) whenever `deviceId` is set**. `deviceId` is assigned after device registration; before it, calls count as remote on the server. Test: `test/device/remote_access_test.dart` "X-PAI-Device-Id is sent once the device is registered and not before" (passed).
- Verbs: get/post/put/patch/delete, `_run` handles errors; a 401 triggers the unauthorized flow (`api_client.dart:279`).

### 3.2 SSE

- `SseClient`/`SseParser` (`chat/sse_client.dart`) parse `text/event-stream`; used by `POST /chat/stream` (`chat_service.dart:48-63`) and the task feed.
- `TaskEventStream` (`tasks/task_event_stream.dart`): one long-lived `GET /tasks/events`; resumes with `Last-Event-ID`, exponential backoff with jitter 1 s to 30 s, a healthy connection (10 s) resets the backoff, an idle watchdog (45 s, server keep-alive is 15 s) drops dead connections, pauses when the app is backgrounded (`WidgetsBindingObserver`), stops on 401 and calls `onUnauthorized`.
- `parseTaskStreamFrame` (`tasks/task_events.dart:60-110`): handles `ready`, `resync`, and `task.*`; malformed JSON never throws.

### 3.3 Device WebSocket

- `DeviceConnectionService` connects to the device WS with the login JWT as `?token=` in the URL (`device_connection_service.dart:58`; logs use `_safeLogUri`). It sends heartbeats and a watchdog marks the socket dead after 90 s of silence (3 x heartbeat; `connection_liveness.dart`). Reconnect is a **fixed 5 s timer** (`:747-761`), not backoff, although the log text says "retrying with backoff" (`:233`).
- Frame types are `DeviceMessageType` in `lib/protocol/device_enums.dart`: connected, ping/pong, heartbeat(+ack), command, sync_plugins_request/response, invoke, result, control(+ack), event, task.*, plan.*.
- On `invoke` the service re-checks the owner's remote-access switch (`remoteInvokeRefusal`, `:502`, using the frame's `source_device_id`) before dispatching (see [PAI-FE-003](device_plugin_runtime.md)).

### 3.4 Terminal socket

`TerminalApi.open` posts `{device_id, password}` to `/terminal/sessions` and receives `{session_id, ticket}`; `streamUri` builds `/terminal/{id}/stream?ticket=&cols=&rows=` (`terminal_api.dart:61-83`) and `connectTerminalSocket` opens it (`terminal_session.dart:41`); the login token never goes in the URL. A 429 maps to "Too many wrong passwords". **Confirmed** against CLAUDE.md "single-use 60 s ticket, login token never in a URL" on the client side (ticket lifetime is server side).

## 4. Claim Check

- "dag.* frames are ignored by the task stream": **confirmed**. `task_events.dart:91` ignores anything not `task.*`, and `ParsedFrame.seq` still advances `Last-Event-ID` (`:58`).

**Cancelling a stream (ISS-0465).** `SseClient` and `ChatService.sendMessageStream` must not be `async*`: a cancel would wait for the next event, and a server that is planning sends only keep-alives. Cancelling closes the connection at once, which is how the server learns that the user pressed Stop.

## 5. Known Limitations

- Fixed 5 s WebSocket reconnect (no backoff/jitter) can synchronize many devices after a backend restart; the SSE feed does use backoff.
- Device WS token travels in the query string (needs the server to keep it out of access logs; not verified here).

## 6. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited document | Audit pass |

## Change history (2026-12-30)

- ISS-0496 fixed: a chat reply stream that goes silent for 40 s (the server writes a keep-alive every 15 s) is finished from the saved chat, asked every 5 s for at most 15 minutes. The app: `SseClient.post(silence:)`, `ChatStreamSilence`, `lib/chat/reply_recovery.dart`. The web chat: `src/pai/api/user/reply-recovery.js`. Neither closes the stream first (closing it stops a request that still runs) nor sends the message again (it could run twice). After a recovery the app drops the progress card, whose last steps are unknown. Tests: `test/chat/reply_recovery_test.dart`, `tests/admin/js/reply_recovery.test.mjs`, `tests/server/test_reply_recovery_script.py`.
