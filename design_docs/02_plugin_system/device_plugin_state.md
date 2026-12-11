# Device Plugin State: Reconcile, Permission Reports, Per-Device Settings

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-007 |
| Title | What the server knows about plugins on a device, and how settings are enforced |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Implemented (permission reports and settings validation Verified by tests 2026-12-11; reconcile route has an ownership gap, see 5) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [plugin_lifecycle.md](plugin_lifecycle.md), [capability_discovery.md](capability_discovery.md), [manifest_and_schema.md](manifest_and_schema.md), [files_plugins.md](files_plugins.md) |
| Implementation references | `src/pai/storage/repositories/device_plugin.py` (`DevicePluginRepository`: `reconcile`, `mark_installed`, `mark_uninstalled`, `set_permissions`, `set_config`, `PERMISSION_STATES`, `NOT_ALLOWED`), `src/pai/plugins/manager.py` (`report_device_permissions`, `get_device_config`, `set_device_config`, `list_device_plugins`), `src/pai/plugins/config_schema.py`, `src/pai/security/manager.py` (`_device_path_policy`, `READ_ONLY_BLOCKED` use), `src/pai/orchestration/capability_router.py` (`not_allowed_on_device`, `_DeviceInstall`), `src/pai/api/routes/plugins.py` (`/device/{id}/...`) |

## 2. Problem

The server's view of "what is on this device" must follow the device (which is authoritative), must not trust a device-supplied
report for more than it needs, and must let the owner restrict a plugin per device (folders, read-only) in a way that is
enforced by the server AND re-enforced by the device.

## 3. Current implementation

### 3.1 `device_plugins` row

`(device_id, plugin_id)` -> `version`, `is_installed`, `enabled_on_device`, `artifact_sha256`, `installed_at`, `last_error`, `config` (JSON), `permissions` (JSON `{resource: granted|denied|pending}`), `permissions_reported_at`.

### 3.2 Reconcile

`POST /plugins/device/{id}/reconcile {plugins: [{id, version, enabled, sha256}]}` -> `DevicePluginRepository.reconcile`: the device is authoritative. Rows absent from the report are marked not installed and not enabled (permissions cleared); reported rows are inserted or overwritten (`version`, `is_installed=true`, `enabled_on_device` from the report, sha, `last_error` cleared); the response lists `added/updated/removed/reported`; the router index is invalidated and `plugin.reconciled` emitted. Reported plugin ids are not validated against the catalog.

### 3.3 Permission reports (advisory)

`POST /plugins/device/{id}/permissions {plugins: {plugin_id: {resource: state}}}` (owner only; 404 for someone else's device; at most 128 plugins and 32 permissions per plugin). `PluginManager.report_device_permissions` keeps an entry only if the plugin is INSTALLED on that device, the resource is declared in that installed version's top-level `permissions`, and the state is one of `granted|denied|pending`; anything else is ignored and listed under `ignored` (never an error, so one odd entry cannot reject the whole report). Uninstall and reconcile-removal clear the stored permissions. The router skips a device whose installed plugin declares a permission reported `denied` or `pending` (plugin-wide, see [capability_discovery.md](capability_discovery.md)), and the diagnosis explains it (`permission_not_allowed_on_device`); the device still re-checks before every call. Only Linux reports (CLAUDE.md).

### 3.4 Per-device settings (`configSchema`)

- Schema from the manifest of the installed version (`config_schema(plugin_id, version)`; falls back to the newest). `GET /plugins/device/{id}/{plugin}/config` returns `{schema, values, defaults, effective}`; `PUT` merges `values` over the stored ones (a `null` resets a key), validates with `config_schema.validate` (422 `invalid_plugin_config` with a message per key), stores, audits (`REMOTE_INSTALL_REQUESTED`, `capability=plugin.config`), and pushes `plugin.config` with the effective values to the device (`delivered=false` if it is offline; the device reads them when it reconnects). Changing another device's settings needs that device's `allow_remote_install` (same rule as installing). An install may carry `config`, saved before the operation starts, and the install command carries the effective config.
- A plugin without `configSchema` properties answers 400 "has no settings".
- Server-side enforcement: `SecurityManager.authorize` reads the effective settings of THAT device (`device_config_lookup` = `PluginManager.get_device_config`, set in `orchestrator.py`) and (a) denies `files.write|delete|move|copy|mkdir|archive|extract` when `readOnly` is true (`READ_ONLY_BLOCKED`), (b) adds `deniedPaths` to the scope, (c) uses `allowedPaths` as the filesystem roots instead of the manifest's `metadata.allowedRoots`. Document indexing reads the same policy (`documents/index.py`). The device enforces them again.
- `/plugins/{id}/config` (GET/POST) is a different, per-USER config blob (`user_plugins.metadata`), not validated against any schema; the body is arbitrary JSON and echoed back.

## 4. Implementation status

Implemented. Verified 2026-12-11 (408 passed in `tests/plugins` + permission-resolve test): `test_device_permissions.py` (14 tests: repository rules, report filtering, router offer/skip/diagnosis, routes refuse other users' devices and anonymous callers, size/shape validation), `test_plugin_config.py` (6 tests: path normalisation, bad keys/types/ranges with per-key reasons, defaults overlay, denied folder inside allowed root, set before install, merge/reset atomically). The reconcile route and the user-level `/config` routes have no test in `tests/plugins`.

## 5. Known limitations

- **Reconcile route has no ownership check.** `reconcile_device` declares no `get_current_user`, `_owned_device` or `enforce_device_scope`. The device-scoped token path pattern (`/plugins/device/{dev}/(reconcile|permissions)` in `security/tokens/device_scope.py`) restricts a DEVICE token to its own id, but a normal login token for user A is not shown to be restricted from reconciling a device id belonging to user B (needs verification end to end; the sibling `permissions` route does check ownership and has a test, `test_route_refuses_someone_elses_device_and_anonymous_callers`). If confirmed it lets any signed-in user mark another user's plugins installed/uninstalled and set their `enabled_on_device`.
- **Settings lookup failure drops the owner's restrictions server-side.** `_device_path_policy` returns `None` on any exception ("never open up"), after which the manifest's roots apply and `readOnly`/`deniedPaths` are ignored by the server check. The device still enforces them, so this is defense in depth only; needs verification whether the comment's intent (fail closed) matches.
- Device-reported permission state is plugin-wide and only advisory; a device that reports nothing is treated as allowed.
- `READ_ONLY_BLOCKED` is a fixed list of capability ids; a new mutating capability in a `configSchema` plugin (for example a future `files.chmod`) is not blocked by `readOnly` unless the list is edited.
- `config_schema` supports only string, boolean, integer, number and list-of-string settings; nothing nested.
- `list_device_plugins` logs a warning ("No device plugin records found") on every call for a device with none, including normal first use.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
