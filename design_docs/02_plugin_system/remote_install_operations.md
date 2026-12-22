# Remote Install Operations

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-006 |
| Title | Tracked plugin install/uninstall operations |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Implemented (tracker Verified by its tests 2026-12-11; HTTP layer and device side not covered by a test run here) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [plugin_lifecycle.md](plugin_lifecycle.md), [device_plugin_state.md](device_plugin_state.md), [plugin_architecture.md](plugin_architecture.md); security (remote access) and device management modules |
| Implementation references | `src/pai/plugins/operations.py` (`PluginOperations`, `describe_failure`, `view_of`), `src/pai/storage/models.py` (`PluginOperationModel`), `src/pai/api/routes/plugins.py` (`install_plugin`, `uninstall_plugin`, `report_install`, `report_uninstall`, `/operations`), `src/pai/api/routes/devices.py` (`plugin.progress` frame handler, line ~650), `src/pai/security/remote_access.py`, `device/src/pai_device/agent/agent.py` (sends `plugin.progress`), `src/pai/event_bus/events.py` (`PLUGIN_OPERATION`) |

## 2. Problem

The first install flow answered "install requested" and left every client polling `GET /plugins/device/{id}/installed`. That
cannot show progress, cannot tell "device never answered" from "still working", and surfaced raw device errors.

## 3. Current implementation

### 3.1 State machine

```
[queued] -> requested -> delivered -> downloading -> verifying -> installing [-> awaiting_permission] -> succeeded | failed
```

- Persisted in `plugin_operations` (`id` hex uuid, user, device, plugin, version, `kind` install|uninstall, `status`, `requested_by_device`, `error_code/message/hint/detail`, timestamps).
- Status only moves forward: after the device has started, `requested`/`delivered` reports are ignored; a terminal operation never changes; reports from a device other than the operation's `device_id` are ignored (`progress` returns `None`).
- One operation per device runs at a time. A second request for the same device is `queued` (the command is NOT sent; the HTTP route stores the sender with `hold`) and is sent when the running one finishes in any way (`_release_next`, under a lock). If a queued send fails, it is failed `device_offline` and the next queued one is tried. Queued operations never time out while waiting.
- A newer request for the same (device, plugin) replaces an older still-open one, which becomes `failed(superseded)` (`create`).
- On server start, operations left active by a previous process are failed `server_restarted` (`start`).

### 3.2 Reporting paths

- WebSocket frames `plugin.progress` from the device (handled in `api/routes/devices.py`, frame type `DeviceFrameType.PLUGIN_PROGRESS`) with `operation_id` and `status`.
- `POST /plugins/{id}/report-install|report-uninstall` (final result; the REST report also writes `device_plugins` via `mark_installed_on_device` / `mark_uninstalled_on_device` / `record_device_error`). If the body has no `operation_id`, the newest running operation for that (device, plugin) is used (`active_for`).
- Failure text: `describe_failure(raw)` maps raw device errors by regex to a stable code (`sha_mismatch`, `no_package_for_device`, `incompatible_version`, `permission_needed`, `device_offline`, `device_timeout`, `no_space`, fallback `install_failed`) plus a plain message and a hint. Clients only see these; raw text stays in `error_detail` (2000 chars). Pattern order matters: for example any message containing "permission" becomes `permission_needed`, and "disk" or "space" `no_space`; a raw error containing several keywords gets the first rule that matches.

### 3.3 Push, not polling

Each change goes to the event bus (`plugin.operation`) and, as `{"type": "plugin.operation", "operation": <view>}`, to every connected device of the owner. `GET /plugins/operations[?device_id&plugin_id&active&limit]` and `/operations/{id}` (owner only) exist for first load and reconnect. The in-chat assistant reads recent operations through `orchestration/builtins/assist.py`.

### 3.4 Watchdog

One asyncio task per operation (`_watchdog`, tick 5 s): device not connected for 20 s -> failed `device_offline`; not queued and no update for 120 s (`STALL_SECONDS`) or age over 900 s (`HARD_LIMIT_SECONDS`) -> failed `device_unresponsive`. Queued operations are exempt; the age of a released queued operation starts when it was released.

### 3.5 Route behaviour (install)

`POST /plugins/{id}/install {device_id, version?, config?}`: refuses built-ins (400 `builtin_plugin`); `remote_access_denial` (owner, remote switch; audited on denial); device must exist (404) and be connected (409); version defaults to the newest the device can run (409 if none); explicit version must exist and be compatible (409 `incompatible_version`), `deviceTypes` and `architectures` must match (400); optional `config` is validated and saved BEFORE the operation is created; then `operations.create`, the `plugin.install` command (with `operation_id`, `requested_by_device`, effective config), `mark_delivered`, audit `REMOTE_INSTALL_REQUESTED`. If the WebSocket send fails the operation is failed `device_offline` and 409 returned. The device re-checks its own `allow_remote_install` switch from `requested_by_device`.
`POST /plugins/{id}/uninstall` is the same minus version/config; it first flips `enabled_on_device` off.

## 4. Implementation status

Implemented. Tracker verified: `tests/plugins/test_operations.py` (11 tests) passed on 2026-12-11 (progress forward only and push to every connected device, owner/target-only reads and reports, plain-words failures, supersede, watchdog offline and silent, restart cleanup, queueing, dead queued send moves on, no timeout while queued). Route-level behaviour was read, not run; related API tests live in `tests/server/test_account_and_remote_access_api.py` and `device/tests/test_cli_operations.py` (not run for this document).

## 5. Known limitations

- **Supersede leaves loose ends.** In `create`, an old open operation is failed `superseded` inside the transaction but no notification is sent for it, its watchdog is not cancelled until its next tick (it then sees a terminal state and exits), and `_release_next` is not called. If the superseded operation was RUNNING on the device, the new request is not queued behind it (it was already marked failed before the busy check) so the device may receive a second command while still installing the first. Needs verification against the device agent's own serialization.
- **Reload fails operations**: see [plugin_lifecycle.md](plugin_lifecycle.md) (`PluginOperations.start()` is called from `PluginManager._on_initialize`).
- `describe_failure` classifies by keyword on free text; an unexpected message can map to a misleading code (for example the word "permission" in a path).
- `PluginOperations` instances are per process (`_held`, `_watchers`, `_released_at` in memory): with several backend workers a queued sender held in one process cannot be released by a report handled in another. The deployment is single-process today (not verified here).
- A queued install whose sender is lost (process restart) is failed `server_restarted` by `start`, never re-sent.
- `uninstall` stores the newest catalog version as the operation's `version`, not the installed one.
- The operation is not tied to the `device_plugins` write: the REST report writes the device state before the operation is advanced; a crash between the two leaves the plugin recorded as installed with an operation still open until the watchdog fails it.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
| 2026-12-22 | 1.1 | `POST /plugins/system/reload` calls `PluginManager.reload_registry` (no `PluginOperations.start`) and invalidates the capability router | ISS-0030 |

**Change 2026-12-22 (low-severity issue pass):** ISS-0040: superseding an operation now pushes its `failed/superseded` state to the owner's devices (`PluginOperations.create`).
