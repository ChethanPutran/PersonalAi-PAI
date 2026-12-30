# Device Architecture

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-001 |
| Title | Device model, registry, connections and presence |
| Module | [03 Device management](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (core covered by few tests, see section 7) |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-30 |
| Version | 1.1 |
| Related Documents | [device_registration.md](device_registration.md), [remote_execution.md](remote_execution.md), [device_agent_package.md](device_agent_package.md), [capability_routing.md](../01_orchestration/capability_routing.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/devices/manager.py` (`DeviceManager`), `registry.py` (`DeviceRegistry`), `models.py` (`DeviceInfo`, `DeviceFrame`, `DeviceMessage`, `DeviceStatus`), `websocket.py` (`WebSocketDeviceConnection`), `connection.py`, `capabilities.py`, `src/pai/api/routes/devices.py`, `src/pai/storage/repositories/device.py` |

## 2. Problem Statement

PAI runs a request on whichever of the user's machines can serve it (phone, desktop, server). The backend therefore needs a
durable record of each device, a live view of which ones are reachable right now, and one channel to push work to them and
receive results. The device that receives a request is not necessarily the one that executes it.

## 3. Goals and Non-Goals

### Goals
- One durable device record per (user, installation), mirrored in an in-memory registry for fast routing.
- Presence that survives restarts and crashed agents without lying ("online" only if connected or recently heartbeating).
- One persistent WebSocket per device for invoke/result and server-pushed state (switches, presence, plugin operations).
- Per-user isolation: a device is never visible to, or usable by, another account.

### Non-Goals
- Choosing which device runs a task: [capability routing](../01_orchestration/capability_routing.md).
- Authorization decisions about running a capability (security module).
- What runs inside the agent: [device_agent_package.md](device_agent_package.md).

## 4. Current Implementation

### 4.1 Components

| Component | Role |
|---|---|
| `DeviceInfo` (pydantic) | The record: id, name, `user_id`, `device_type`, `platform`, `architecture`, versions, `capabilities`, `metadata`, `status`, `last_seen`, and four owner switches `allow_remote_install`, `allow_remote_invoke`, `allow_log_streaming`, `allow_terminal` (all default `False`). |
| `DeviceRegistry` | In-memory dict under an `asyncio.Lock`; `all(user_id)` filters by `device.user_id`; `find(DeviceFilter)`; `heartbeat()` sets ONLINE and `last_seen`. |
| `DeviceManager` (a `Manager`) | Facade. DB is the durable copy (`DeviceRepository`), registry the runtime copy; every state change is written to both. Loads all rows at `_on_initialize`, publishes `DEVICE_*` events, invalidates the `CapabilityRouter` cache on every change that affects routing. |
| `WebSocketDeviceConnection` | Server end of the socket (`connect`, idempotent `disconnect`, `send`). The route owns `accept()`. |
| `DeviceFrame` / `DeviceMessage` | `DeviceFrame` is a frame received from a device (`extra="allow"`); `DeviceMessage` is what the backend sends (`invoke`, `control`, ...). Types are in `pai.common.enums.device.DeviceMessageType`. |

### 4.2 Connection lifecycle (`WS /api/v1/devices/{id}/ws?token=<jwt>`)

1. Token from the query string must decode as a login token (`decode_access_token`) or as a device token for exactly this device id. Failure: the socket is accepted, an `error` frame is sent, then close 4401 (`missing_token` / `invalid_token`).
2. Unknown device id: `error` `device_register_failed`, close 4500. Device owned by another user: close 4003 (`device_not_owned`).
3. `WebSocketDeviceConnection.connect()` then `DeviceManager.attach_connection()`: an older connection for the same id is closed with code 4409 ("replaced", `WS_CLOSE_REPLACED`), status ONLINE (registry and DB), events `DEVICE_STATUS` and `DEVICE_CONNECTED`, router cache invalidated, and `device.presence` pushed to the owner's other connected devices.
4. The server sends one `connected` frame: `device_id`, `remote_access` {install, invoke}, `device_switches` {allow_log_streaming, allow_terminal}. Then it syncs watches and re-opens waiting channels.
5. Loop: each frame is validated into `DeviceFrame` and dispatched by `dispatch_device_frame` (`ping`, `heartbeat`, `result`, `control_ack`, `stream.*`, `plugin.progress`, `channel.*`, `terminal.*`, `event` incl. `agent_ready` and `watch.report`). Unknown types are logged. A malformed frame is skipped, not fatal.
6. No frame for 90 s ends the loop (`HEARTBEAT_TIMEOUT_SECONDS`); the agent sends a heartbeat every `heartbeat_interval` (device `config.py`).
7. `finally`: `detach_connection(device_id, connection)`. If the device has meanwhile reconnected (the stored connection is a newer one) the stale cleanup changes nothing (`test_stale_detach.py`). Otherwise status OFFLINE, events, presence push, router invalidation; channels and terminal are told the device left.

### 4.3 Presence rules

- Startup: stored `status` is trusted only for ids with a live connection; everything else is loaded as OFFLINE and `mark_offline_except` rewrites the DB (`_load_from_db`).
- A device without a live WebSocket stays ONLINE only while heartbeats arrive: `STALE_PRESENCE_SECONDS = 90`, applied lazily in `list_devices` (`_expire_stale_presence`). HTTP heartbeat: `POST /devices/{id}/heartbeat` (owner or the device's own token).
- `send()` refreshes `last_seen` on success and writes a `tool_call` trace record for the frame.
- `DeviceManager.note_activity(device_id)` calls hooks on every send; the managed-server idle timer uses it ([managed_cloud_server.md](managed_cloud_server.md)).

### 4.4 REST surface (`src/pai/api/routes/devices.py`, prefix `/devices`)

`POST /register`, `GET /list/{user_id}` (own id only), `PATCH /{id}` (rename), `DELETE /{id}`, `POST /{id}/disconnect`, `POST /{id}/heartbeat`,
`GET|PUT /{id}/remote-access|log-streaming|terminal-access`, `POST /{id}/invoke` (plugin tester, goes through the real task pipeline), `POST|DELETE /{id}/trust`,
`POST /enroll`, `POST /token/refresh`, `POST|GET|DELETE /{id}/crash-report(s)`. Details: [device_registration.md](device_registration.md), [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md), [remote_access_switches.md](remote_access_switches.md), [crash_reports.md](crash_reports.md).

## 5. Known Limitations

- `src/pai/devices/connection.py` (`LocalDeviceConnection`, `HTTPDeviceConnection`, `DeviceConnectionFactory`) and `capabilities.py` (`CapabilityRegistry`, `device_has_*`) are exported from `pai.devices` but not used by any runtime code (grep over `src/`). `DeviceRegistration.connection_type/connection_config` are accepted but only traced. Dead code (see README issues).
- `DeviceManager.__init__(config=DeviceConfig)` accepts the `devices:` config group and never stores it; `allow_remote_access`, `allow_local_access`, `allow_web_access` in `src/pai/config/models/devices.py` have no reader.
- `DeviceManager._resolve_device_or_reload` (registry miss on WS attach) builds `DeviceInfo` without the four `allow_*` switches, so they read as off until the next full load. Fail-closed, but a silent loss.
- The route docstring of `device_websocket` says a missing device is auto-registered; the code closes with 4500 instead.
- `DeviceMessage.sucess` (typo) and `DeviceMessageType.STREAME_FRAME` (value `"stream.frame"` is correct) are misspelled public names.
- Registry state is per process: a second backend process would not see connections (single-process design; not stated anywhere).
- The device WebSocket carries the login token in the URL query string (`?token=`), unlike the terminal, which uses a single-use ticket. Security audits it separately.
- Trust endpoints: `DELETE /{id}/trust` does not check device ownership (it keys on the caller's user id).

## 6. Implementation Tasks / Acceptance (for follow-up)

- Delete or wire the unused connection factory, `CapabilityRegistry` and `DeviceConfig` fields.
- Carry the four switches through `_resolve_device_or_reload`.
- Add tests listed in section 7.

## 7. Implementation Status and Verification

Implemented. Run on 2026-12-11: `tests/devices tests/managed_servers tests/security/test_device_enrollment.py` = 109 passed. The device-specific tests that exist are `tests/devices/test_stale_detach.py`, `test_reinstall_dedupe.py`, and the WebSocket case in `tests/security/test_device_enrollment.py`. There are no unit tests for `DeviceRegistry`, `_expire_stale_presence`, `attach_connection` presence push, the 90 s socket timeout or `DeviceFrame` dispatch (gap).

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-30 | 1.1 | A replaced connection is closed with 4409. The app then stays off until the user picks "Use here"; before, two copies of the app with one device id closed each other for ever. App versions before this, and `pai-device`, treat 4409 as any other close and reconnect | ISS-0506 |

**Change 2026-12-22 (low-severity issue pass):** ISS-0023/0024/0026: stale docstrings and READMEs corrected; `STREAME_FRAME` -> `STREAM_FRAME` (wire value unchanged) and `DeviceMessage.sucess` -> `success`; tests `tests/devices/test_registry_and_isolation.py` (no-`pai`-import AST test, `DeviceRegistry`).
