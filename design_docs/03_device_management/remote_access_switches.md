# Remote Access Switches

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-005 |
| Title | Per-device owner switches (remote install/use, log streaming, terminal) |
| Module | [03 Device management](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified for storage, push and the device-side re-check; the server enforcement call sites were located, not audited (security module) |
| Owner | Device management / security |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [remote_execution.md](remote_execution.md), [device_architecture.md](device_architecture.md), [managed_cloud_server.md](managed_cloud_server.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/remote_access.py` (`remote_access_denial`), `DeviceManager.set_remote_access|set_log_streaming|set_terminal_access|device_switches`, routes `GET|PUT /devices/{id}/remote-access|log-streaming|terminal-access`, `DeviceRepository.set_*`, agent `_apply_remote_access`, `_apply_device_switches`, `_is_remote`, `_sync_remote_access_from_config`, `DeviceFile.remote_access` in `device/src/pai_device/config_file.py` |

## 2. Problem Statement

Acting on a device from outside it (another of the user's devices, the web, a schedule, an agent) is more dangerous than the
device acting on itself. The owner must decide, per device, what outside callers may do, and a compromised or buggy server
must not be the only gate.

## 3. Goals and Non-Goals

### Goals
- Four booleans per device, all off by default: `allow_remote_install`, `allow_remote_invoke`, `allow_log_streaming`, `allow_terminal`.
- One server rule used by every path, fail-closed; the device re-checks and fails closed until told.
- Changes are owner-only, audited, applied to the live device at once.

### Non-Goals
- The authorization policy engine (security module). Terminal password and ticket flow (terminal document). Built-in plugins are per user, not per device, and these switches do not apply to them (CLAUDE.md).

## 4. Current Implementation

### 4.1 Server rule

`remote_access_denial(device_manager, user_id, target_device_id, source_device_id, kind)`:
unknown or other user's device returns `device_not_found` (same answer for both); `source_device_id == target` is local and allowed; `install` needs `allow_remote_install`, `invoke` needs `allow_remote_invoke`, else a code (`remote_install_disabled`, `remote_invoke_disabled`) and a plain message telling the owner which switch to turn on. Callers found by grep: `security/manager.py` (`authorize`, every plugin run), `api/routes/plugins.py` (install/uninstall/enable/disable), `documents/service.py`, `watch/service.py`, `channels/service.py`.

"From the device itself" is the `X-PAI-Device-Id` header (`get_source_device_id`), or the token's bound device for a device credential.

### 4.2 Changing a switch

Owner-only routes (someone else's device: 404). `PUT /remote-access` takes `allow_remote_install` / `allow_remote_invoke` (`None` leaves unchanged); `PUT /log-streaming` and `PUT /terminal-access` take one boolean. Each: persist (`DeviceRepository`), mirror into the registry, write an audit event with before/after (`DEVICE_REMOTE_ACCESS_CHANGED`, `DEVICE_LOG_STREAMING_CHANGED`, `DEVICE_TERMINAL_CHANGED`), push to the device if connected, and invalidate the router (remote access). Turning log streaming or terminal off also closes that device's open channels / shells (`channels.streaming_disabled`, `terminal.switch_disabled`).

### 4.3 Pushed to the device

- On connect, the `connected` frame carries `remote_access {install, invoke}` and `device_switches {allow_log_streaming, allow_terminal}`.
- Later changes: `device.remote_access` frame, or `device.switches` frame (only the changed key).
- Agent state starts as all-false. `_is_remote(source)` is true for an empty source or a different id. `plugin.install|uninstall` from a remote source without `install` is refused with `error_code=remote_install_disabled` and reported failed; `invoke` frames from a remote source without `invoke` get a failed `result`. Channels also check `remote_invoke_allowed`. `allow_terminal` is re-checked at every open and every input batch; turning it off kills the shells.

### 4.4 Config-file override (device side)

`remote_access.install|invoke` in the agent's YAML (or `PAI_REMOTE_INSTALL` / `PAI_REMOTE_INVOKE`) is applied to the backend ONCE per agent start through `PUT /devices/{id}/remote-access`, only for keys set and only when they differ. After that it is the owner's setting like any other, so a later change in the app is not undone by a reconnect. Unset keys are never touched.

### 4.5 Defaults

Normal devices: all four off. Managed cloud servers: the owner chooses at creation; defaults are install and invoke on, terminal and log streaming off ([managed_cloud_server.md](managed_cloud_server.md)).

## 5. Known Limitations

- `set_terminal_access` publishes no event on the bus, unlike `set_log_streaming` and `set_remote_access` (`DeviceManager`, no `EventType` for it).
- Switch values survive in the DB; the registry-miss reload path (`_resolve_device_or_reload`) drops them (see [device_architecture.md](device_architecture.md)).
- A device whose switch state arrives late (reconnect) runs closed until the `connected` frame; intended.
- `_sync_remote_access_from_config` means anyone who can edit the agent's local YAML or env can turn on remote use for that device in the owner's name (the agent signs in as the owner). This is the documented design, noted because it widens the trust boundary to the device's file system.
- Account-level admin cannot change another user's switches (404 by design).

## 6. Implementation Tasks / Acceptance (for follow-up)

- Add an event for terminal switch changes.
- Add a route-level test for the `terminal-access` and `log-streaming` audit entries (not found in the tests run here).

## 7. Implementation Status and Verification

Verified for the scope above. Run 2026-12-11: `tests/plugins/test_remote_access.py`, `tests/server/test_account_and_remote_access_api.py`, `tests/update` = 26 passed; `tests/managed_servers/test_servers_api.py` inside the 109-pass run; device side `device/tests/test_device_remote_access.py`, `test_remote_access_from_config.py`, `test_terminal.py` inside the 489-pass run.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
