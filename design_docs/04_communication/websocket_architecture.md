# WebSocket Architecture

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-COM-001 |
| Title | The device WebSocket and the other WebSocket endpoints |
| Module | [04 Communication](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (no dedicated test of the connect/dispatch loop; related behaviour is covered by the feature tests, see section 8) |
| Owner | Communication |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [message_protocol.md](message_protocol.md), [03 device architecture](../03_device_management/device_architecture.md), [03 enrollment](../03_device_management/device_enrollment_and_credentials.md), [06 device executor protocol](../06_executors/device_executor_protocol.md), [sse_streaming.md](sse_streaming.md), [live_terminal.md](live_terminal.md), [channels_log_tail.md](channels_log_tail.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/api/routes/devices.py:604-680` (`dispatch_device_frame`), `:684-885` (`device_websocket`), `src/pai/devices/websocket.py` (`WebSocketDeviceConnection`), `src/pai/devices/manager.py:933-990` (`DeviceManager.send`), `device/src/pai_device/agent/agent.py:465-550` (agent dispatch), `frontend/lib/device/device_connection_service.dart` |

## 2. Problem Statement

Every device (phone, desktop, server, managed container) must be reachable from the backend without a public address. The device therefore
opens ONE outbound WebSocket to the backend; everything the backend wants to do to it (invoke a plugin, cancel, open a terminal, relay a transfer,
start a log channel, push a switch change) and everything the device reports (results, progress, log lines, shell output) rides that socket.

## 3. Goals and Non-Goals

### Goals
- One authenticated, long-lived, multiplexed connection per device; the newest connection for a device replaces the old.
- Liveness detection in both directions.
- Hot-path frames (`channel.*`, `terminal.*`) are never logged and are scoped to the sending device.

### Non-Goals
- The frame vocabulary and models ([message_protocol.md](message_protocol.md)).
- Device identity, registry, presence and remote-access switches ([module 03](../03_device_management/README.md)).

## 4. Current Implementation

### 4.1 Endpoints (WebSocket)

| Endpoint | File | Auth | Purpose |
|---|---|---|---|
| `WS /api/v1/devices/{id}/ws` (header, `?ticket=`, deprecated `?token=`: ISS-0442) | `api/routes/devices.py:684` | login JWT, or a device-scoped JWT whose `dev` equals `{id}` | the device socket (this document) |
| `WS /tasks/{session_id}/stream` | `api/routes/tasks.py:391` | login JWT as `Authorization: Bearer`, single-use `?ticket=`, or the deprecated `?token=` (ISS-0442) | chat-session status and confirmation requests ([sse_streaming.md](sse_streaming.md)) |
| `WS /channels/{id}/stream?ticket=&from_seq=` | `api/routes/channels.py:103` | single-use 60 s ticket | log viewer ([channels_log_tail.md](channels_log_tail.md)) |
| `WS /terminal/{id}/stream?ticket=&cols=&rows=` | `api/routes/terminal.py:108` | single-use 60 s ticket | shell viewer ([live_terminal.md](live_terminal.md)) |
| `WS /agents/{id}/ws`, `WS /voice/stream` | `api/routes/agents.py`, `voice.py` | login JWT | out of scope here (modules 11 and voice) |
| `WS /devices/ws/permissions`, `/devices/ws/translate` | `api/routes/devices.py:888-909` | **none** | leftovers; see section 7 item 5 |

### 4.2 Connect sequence (device socket)

1. No `token` or an invalid one: the socket is **accepted**, an `error` frame (`missing_token` / `invalid_token`) is sent, then close **4401**. (Accept-first is deliberate so Dart clients see a close code, not a bare 403.)
2. `decode_access_token` (login JWT) or, failing that, `decode_device_token` with `dev == device_id`.
3. Device not in the registry: `error: device_register_failed`, close **4500**. (The docstring still says "auto-register"; ISS-0023.)
4. Device owned by another user: `error: device_not_owned`, close **4003**.
5. Accept, wrap in `WebSocketDeviceConnection`, `DeviceManager.attach_connection` (a newer socket replaces an older one), then send `connected` with `remote_access` (`install`, `invoke`) and `device_switches` (the owner switches the device enforces itself and fails closed on until told).
6. `watches.sync_device` hands the device its watches; `channels.device_connected` re-opens any channel waiting in `source_lost`.

### 4.3 Receive loop and liveness

- `receive_json` with a **90 s** timeout (3x the client heartbeat): no frame in 90 s closes the socket as stale (`devices.py` loop around line 830).
- A non-JSON or unparsable frame is logged and skipped; a JSON frame that is not a valid `DeviceFrame` (`type` missing) is skipped.
- Each valid frame goes to `dispatch_device_frame` **inline**, awaited before the next `receive_json`: a slow handler delays heartbeat reads (the 90 s budget makes this a non-issue in practice).
- On exit (any reason): `detach_connection`; if no newer socket is attached, `ChannelService.device_disconnected` and `TerminalService.device_disconnected` end that device's channels and shells.

### 4.4 Dispatch table (device -> backend)

| `type` | Handler |
|---|---|
| `ping` / `heartbeat` | `pong` / `registry.heartbeat` + `mark_seen` + `heartbeat_ack` |
| `result`, `control_ack`, `stream.start|frame|end` | `DeviceExecutor` / `TaskManager.on_stream_frame` ([06 executors](../06_executors/device_executor_protocol.md)) |
| `plugin.progress` | `PluginOperations.progress` (only the operation's own device counts) |
| `channel.data`, `channel.event` | `ChannelService.on_device_frame` (not logged; ignored unless the channel belongs to this device) |
| `terminal.output|ready|exit` | `TerminalService.on_device_frame` (not logged; own sessions only) |
| `event` | `event: agent_ready` (device lists the channel kinds it can produce) -> `channels.note_device_kinds`; `event: watch.report` -> `WatchService.on_report`; others logged at INFO with the whole frame |
| anything else | warning "Unknown device message type" |

Every inbound frame also passes `frame_trace.record("in", ...)` (traces only frames whose `request_id` is bound to an invoke; `channel.*` and `terminal.*` types are in `_SKIP`, `observability/frames.py:25`).

### 4.5 Backend -> device sending

`DeviceManager.send(device_id, payload)` raises `RuntimeError` if the device is not connected, dumps a `DeviceMessage` to JSON or takes a plain dict, **logs a tool call for every frame** with `capability = payload.get("capability") or "unknown"` (frame metadata only: type, request id, task id, idempotency key, attempt, source device; terminal input data and log lines are not in it), records non-invoke frames for tracing, sends, and touches the device's presence. Frame builders live with their features (`transfer.*` in `TransferService`, `terminal.*` in `TerminalService`, `channel.*` in `ChannelService`).

### 4.6 Device and app sides

- `pai-device`: `agent.py:465-550` dispatches by `type`: `connected`, `watch.set`, `device.remote_access`, `device.switches`, `terminal.*`, `channel.*`, `plugin.*`, `transfer.upload|download`, `ping/pong/heartbeat_ack`, `device.presence`, and ignores (forwards to UI hooks) `task.*`, `plan.*`, `schedule.*`, `agent.*`, `transfer.progress`, `managed_server.*`. It has no `control` handler (ISS-0017, [06](../06_executors/device_executor_protocol.md)).
- Flutter app: `DeviceConnectionService` switches on the `DeviceMessageType` enum in `frontend/lib/protocol/device_enums.dart`; unknown types parse to `null` and are dropped.

## 5. Status with evidence

Implemented. Evidence: the connect/auth rules and frame routing were read line by line; behaviour is exercised indirectly by `tests/integration` rigs (fake device), `tests/channels/test_channel_roundtrip.py`, `tests/server/test_terminal_api.py`, `tests/transfer/test_transfer_roundtrip.py`, all passing in the run recorded in the [module README](README.md). There is no test of `device_websocket` itself (close codes 4401/4003/4500, 90 s stale timeout, newest-wins replacement) or of `dispatch_device_frame`'s unknown-type branch (also ISS-0026).

## 6. Claims in CLAUDE.md checked against the code

| CLAUDE.md says | Verdict |
|---|---|
| "`DeviceExecutor` - WebSocket invoke/result frames to mobile/desktop" | Confirmed (`devices.py:626-631`) |
| "The device already holds an outbound WS to the backend; the viewer opens a second WS ... single-use 60 s ticket, the login token never goes in a URL" (terminal) | Confirmed for terminal and channels (`terminal/service.py:69` `TicketStore(ttl_s=60.0)`, `channels/service.py:128`, `channels/tickets.py`); **but the device socket, the chat-status/confirmation socket and the voice socket do take the login JWT in `?token=`** (`devices.py:700`, `tasks.py:408`, `frontend/lib/services/voice/voice_socket.dart:57`). Server access logging is off in `main.py:25` (`access_log=False`), but the documented alternative start `uvicorn pai.server.app:create_app --factory --reload` leaves uvicorn's access log on, which prints the query string, and a reverse proxy may log it too. Login tokens live 7 days (CLAUDE.md "Login tokens") |
| "A device token can never ... open terminals"; device WS accepts a device token only when `dev` equals the path id | Confirmed (`devices.py:716-725`) |
| "Device-reported ... frames carry its switches" (`connected` and `device.remote_access`) | Confirmed for `connected` (`devices.py:811-826`) |

## 7. Known Limitations

1. Login JWT in WebSocket query strings (above). Also logged: on a decode failure the route logs the token's first 8 and last 8 characters (`devices.py:731`), the tail being part of the signature.
2. `channel.data` has no per-device rate limit at the socket; limits are enforced device-side and by the ring buffer/validation server-side ([channels_log_tail.md](channels_log_tail.md)).
3. No application-level ack or sequence on the socket: a frame sent while the peer is gone is lost (`send` raises only if the socket is already known disconnected).
4. Unknown-type frames are only logged; `sync_plugins_request/response` exist in the enum and the Dart app handles them, but nothing in the backend sends or dispatches them (dead protocol).
5. **Unauthenticated WebSocket routes (High, confirmed by reading code and Starlette).** `AuthMiddleware` is a `BaseHTTPMiddleware`, which passes every non-`http` scope straight through (`.venv/.../starlette/middleware/base.py:102-104`), so WebSocket routes must authenticate themselves. `WS /api/v1/devices/ws/translate` (`devices.py:898-909`) and `WS /api/v1/devices/ws/permissions` (`:888-897`) do not: they `accept()` any client. `live_translate` appends every received `audio` frame (`audio_buffer += base64.b64decode(data["data"])`) to an unbounded in-memory buffer that nothing reads or caps, so one unauthenticated client can exhaust server memory; `permission_ws` writes any received message to the INFO log (log injection). Both are leftovers ("unchanged" in the section comment) with no caller found in `src/` or `frontend/lib`.

## 8. Tests

`tests/integration/*` (rig with scripted device), `tests/channels/test_channel_roundtrip.py`, `tests/server/test_terminal_api.py`, `tests/transfer/test_transfer_roundtrip.py`, `device/tests/test_terminal.py`, `device/tests/test_transfer.py`; frontend: `frontend/test` (not run). Missing: the items listed in section 5.

## 9. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audit written from source | Replace the placeholder map |
