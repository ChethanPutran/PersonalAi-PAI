# Plugin Lifecycle

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-003 |
| Title | Plugin lifecycle: shipped, enabled by the user, installed on a device, enabled on the device, updated, removed |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Partially Implemented (flows work; `/plugins/system/reload` and `GET /plugins` have defects, section 5) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [plugin_architecture.md](plugin_architecture.md), [capability_discovery.md](capability_discovery.md), [remote_install_operations.md](remote_install_operations.md), [device_plugin_state.md](device_plugin_state.md), [plugin_versioning_and_release.md](plugin_versioning_and_release.md) |
| Implementation references | `src/pai/plugins/manager.py` (`enable`, `disable`, `set_device_enabled`, `mark_installed_on_device`, `mark_uninstalled_on_device`, `reconcile_device_plugins`, `record_device_error`), `src/pai/storage/repositories/plugin.py` (`UserPluginRepository`), `src/pai/storage/repositories/device_plugin.py` (`DevicePluginRepository`), `src/pai/storage/models.py` (`UserPluginModel`, `DevicePluginModel`, `PluginOperationModel`), `src/pai/api/routes/plugins.py`, `src/pai/security/remote_access.py` |

## 2. Problem

A plugin is several different states at once: a folder on the server, something the USER authorized, something a DEVICE holds,
and something the device owner switched on. The runtime lifecycle of a plugin process (`BasePlugin.PluginState`) is a separate,
unused notion; the persistent facts below are what actually decide behaviour.

## 3. Current implementation

### 3.1 The states and where they live

| Fact | Stored in | Written by |
|---|---|---|
| Version exists, runs on this runtime | Registry (memory), rebuilt at startup or `POST /plugins/system/reload` | `PluginRegistry.discover` |
| User authorized the plugin | `user_plugins.is_enabled` (+ per-user `metadata` config) | `POST /plugins/{id}/enable|disable`, `POST /plugins/{id}/config` |
| Installed on a device (version, sha256) | `device_plugins.is_installed`, `version`, `artifact_sha256`, `installed_at` | `report-install`, `report-uninstall`, `reconcile` |
| Enabled on that device | `device_plugins.enabled_on_device` | `enable|disable` with `device_id`, `uninstall`, `reconcile` |
| What the user allowed on the device | `device_plugins.permissions`, `permissions_reported_at` | `POST /plugins/device/{id}/permissions`, cleared on uninstall |
| Per-device settings | `device_plugins.config` | `PUT /plugins/device/{id}/{plugin}/config`, install `config` |
| Last failure | `device_plugins.last_error` (512 chars) | `report-install` with `success=false` |
| An install/uninstall in progress | `plugin_operations` | `PluginOperations` ([remote_install_operations.md](remote_install_operations.md)) |

A capability is offered only when ALL of: user enabled, device online, `is_installed AND enabled_on_device`, version compatible,
no reported permission denied ([capability_discovery.md](capability_discovery.md)). Built-in plugins (`agent`, `web_search`, `notes`, `maps`, `documents`) skip the device facts: they are switched per user only and `install` on a device is refused with `builtin_plugin` (400).

### 3.2 Transitions

```
shipped (manifest on disk)
   | POST /plugins/{id}/install {device_id, version?, config?}           (owner; remote => target's allow_remote_install)
   v
operation requested/queued -> delivered -> downloading -> verifying -> installing [-> awaiting_permission]
   | device: POST /plugins/{id}/report-install {success}  (+ plugin.progress frames)
   v
installed on device, enabled_on_device = false                           (mark_installed: new row is NOT enabled)
   | POST /plugins/{id}/enable {device_id}      (also sets user_plugins.is_enabled = true)
   v
offered to the planner (if device online and version/permissions ok)
   | POST /plugins/{id}/disable {device_id}     (sets user_plugins.is_enabled = false for the USER, then the device flag)
   | POST /plugins/{id}/uninstall {device_id}   (sets enabled_on_device = false immediately, then operation)
   v
report-uninstall -> is_installed = false, enabled_on_device = false, installed_at/permissions cleared
```

Notes taken from the code:

- `enable` is two writes: `PluginManager.enable(user_id, plugin_id)` (user level) and, when a `device_id` is given, `set_device_enabled`. A failure of the second is only logged (`failed to set device enabled flag`) while the route still answers `status: enabled`.
- `disable` with a `device_id` also switches the plugin off for the USER on all devices (`pm.disable` is unconditional). Disabling on one device therefore removes it from the others' offered capabilities too, until the user enables it again. Needs product confirmation: it may be intended ("user authorization"), but the docstring in `UserPluginModel` says `is_enabled` is user authorization, not per-device state.
- `mark_installed` on an existing row keeps `enabled_on_device` as it was; on a new row it is `false`. A reinstall after an uninstall therefore starts disabled (uninstall cleared it).
- `reconcile` (`POST /plugins/device/{id}/reconcile`) treats the DEVICE as authoritative: missing plugins are marked uninstalled (permissions cleared), unknown ones are inserted as installed with the flag the device reports, version/enabled/sha are overwritten. It runs after a device (re)connects, so a plugin installed or removed while the server was away is picked up.
- Update = install of a newer version over the old one (`install` with `version` omitted picks the newest version this device can run, `plugin_manager.registry.entry_compatibility(manifest, device_app_version)`); `GET /plugins/updates` tells the client what is available. There is no automatic update, no rollback endpoint, and no downgrade guard beyond the explicit `version` parameter (any version the registry holds can be requested, so an older one can be installed; the old folders are kept on purpose, see [plugin_versioning_and_release.md](plugin_versioning_and_release.md)).
- Events: `plugin.enabled`, `plugin.disabled`, `plugin.device_enabled`, `plugin.installed`, `plugin.uninstalled` are published `distributed=True`; config, permission and reconcile events are local. Every change calls `CapabilityRouter.invalidate`.
- `POST /plugins/system/reload` (admin): clears nothing in the registry directly; it calls `_on_initialize`, which re-runs discovery, reloads sensitive/file-parameter rules and calls `PluginOperations.start()`. See defects below.

### 3.3 Authorization of lifecycle changes

Every device-targeting change goes through `remote_access_denial` (`pai.security.remote_access`): the target must be the caller's own device (someone else's = 404), and acting from another device (or the web, or no `X-PAI-Device-Id`) needs the target's `allow_remote_install` switch; denials are audited (`REMOTE_INSTALL_DENIED`). Covered routes: install, uninstall, enable, disable, device config PUT. `report-install`/`report-uninstall` need the owner (and `enforce_device_scope` for device tokens). `permissions` and `installed` are owner-only.

## 4. Implementation status

Partially Implemented. The state model, install/uninstall/enable/disable flows, reconcile and permission reports are implemented and covered by `tests/plugins/test_operations.py`, `test_device_permissions.py`, `test_remote_access.py`, `test_plugin_config.py` (all passed in the 2026-12-11 run: 408 passed for `tests/plugins` plus the permission-resolve test). Defects found (see README gaps): reload fails running operations; `GET /plugins` always returns an empty list; `/plugins/device/{id}/reconcile` has no ownership check. `PluginManager.enable/disable`, the install/enable/disable routes and `DevicePluginRepository.mark_installed` have no dedicated test in `tests/plugins` (routes are exercised partly in `tests/server/test_account_and_remote_access_api.py` and `tests/server/test_builtin_plugins_api.py`, which were not run for this document).

## 5. Known limitations

- **Reload closes live operations.** `POST /plugins/system/reload` -> `PluginManager._on_initialize` -> `PluginOperations.start()`, which marks every active operation `failed(server_restarted)`. An admin or `bump_plugin.py --reload-backend` therefore fails installs that are in flight, although no restart happened. Reload also does not call `_invalidate()` for the router and reports `plugin_count: 0` (reads the unused `_catalog`).
- **`GET /plugins` returns nothing.** `PluginManager.list_user_plugins` builds `enabled_map = {plugin_id: is_enabled}` and then filters `UserPluginModel` rows with `p.id in enabled_map` (the integer row id), so the list is always empty when `enabled` is None; with `enabled` set it compares `enabled_map.get(p.id, False)`, also by row id. Clients that need the user's plugin state read `/account/plugins` instead. It also returns raw ORM rows.
- **`POST /plugins/device/{device_id}/reconcile`** has no `get_current_user`, `_owned_device` or `enforce_device_scope` call in the route (compare `/device/{id}/permissions`). Whether `AuthMiddleware` authenticates it, and whether any authenticated user can reconcile another user's device by id, was not tested (needs verification), but the route-level ownership rule stated for the sibling routes is missing.
- `uninstall` records the operation's `version` as the newest catalog version (`plugin.version`), not the version installed on the device, and flips `enabled_on_device` to false before the device has confirmed anything (a failed uninstall leaves the plugin installed but disabled).
- Superseding an open operation for the same (device, plugin) marks the old one failed `superseded` without notifying watchers or releasing the next queued operation ([remote_install_operations.md](remote_install_operations.md)).
- Audit coverage is uneven: a granted install request (`REMOTE_INSTALL_REQUESTED`), a granted config change (same event type, `capability=plugin.config`) and every remote-access denial are recorded; a granted uninstall, enable, disable and reconcile are not.
- `base.py` `PluginState` (created/initialized/running/stopped/failed) describes an in-process plugin runtime that no code uses.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |

**Change 2026-12-22 (low-severity issue pass):** ISS-0041: uninstall, enable and disable are audited (`REMOTE_INSTALL_REQUESTED` / `PLUGIN_ENABLED` / `PLUGIN_DISABLED`); the all-devices scope of `disable` with a `device_id` is unchanged, pending an owner decision.
