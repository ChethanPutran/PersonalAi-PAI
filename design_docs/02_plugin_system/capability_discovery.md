# Capability Discovery

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-002 |
| Title | How a capability becomes visible to the planner: catalog, per-version manifests, per-user and per-device gates |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Implemented |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [plugin_architecture.md](plugin_architecture.md), [plugin_lifecycle.md](plugin_lifecycle.md), [device_plugin_state.md](device_plugin_state.md), [capability routing (01)](../01_orchestration/capability_routing.md) |
| Implementation references | `src/pai/plugins/registry.py` (`_rebuild_latest`, `get_compatible_plugins`, `entry_compatibility`), `manager.py` (`get_catalog`, `get_manifest`, `get_plugin_index_for_device`, `list_device_plugins`), `src/pai/orchestration/capability_router.py` (`_build_index`, `_device_enabled_plugin_ids`, `describe_with_schema`), `src/pai/plugins/updates.py`, `src/pai/version.py` (`check_compatibility`), `src/pai/api/routes/plugins.py` (`/catalog`, `/updates`, `/{id}/versions`) |

## 2. Problem

"What can PAI do for this user right now?" depends on four independent facts: what plugin versions the server ships, whether
this runtime and the device's app can run them, whether the user turned the plugin on, and whether an ONLINE device really has
it installed and enabled. Discovery must combine them without ever advertising something that would be refused.

## 3. Current implementation

### 3.1 Two different "discoveries"

1. **Catalog discovery** (this module): what the server ships and what a given device could install (`GET /plugins/catalog`, `/plugins/{id}/versions`, `/plugins/updates`).
2. **Capability discovery for a user** (`CapabilityRouter._build_index`, owned by [module 01](../01_orchestration/capability_routing.md), documented here from the plugin side): which capability ids the planner is offered and on which device each runs.

The registry also keeps its own `_capability_registry` (capability -> plugin id -> newest-compatible `PluginInfo`), but nothing outside the registry reads it (see [plugin_architecture.md](plugin_architecture.md) section 3.6); the router derives its index itself.

### 3.2 Catalog queries

- `GET /plugins/catalog` (login): for EACH of the caller's devices returns `PluginManager.get_plugin_index_for_device(platform, architecture, device_type, app_version)`. 404 when the user has no devices.
- `PluginRegistry.get_compatible_plugins(platform, architecture, app_version)`: one entry per plugin id for that platform/arch: the newest version whose `check_compatibility` passes for this runtime AND the device's app version. A plugin with no runnable version is still returned with `compatible=false` and `incompatibleReason` (so the UI can explain). `app_version=None` skips the app check (a device that never reported a version is not locked out; the client re-checks).
- `check_compatibility` (`pai/version.py`) reasons: `schema_unsupported` (outside `MANIFEST_SCHEMA_MIN..MAX`, currently 1..2), `runtime_too_old` (`runtime.minPaiVersion` > runtime), `app_too_old` (`runtime.minAppVersion` > device app).
- `GET /plugins/{id}/versions[?device_id=]`: every version with changelog, `minPaiVersion`, `minAppVersion`, `schemaVersion` and compatibility (`updates.version_summary`).
- `GET /plugins/updates[?device_id=]`: per device, installed plugins with a newer runnable version, the changelog of every skipped version, a `blocked` entry for a newer-but-unrunnable version, and the capability diff `added/removed/changed` computed from the two manifests (`updates.capability_diff`; "changed" compares only the `parameters` schema, not risk, confirmation or output shape).
- `GET /plugins/{id}/manifest.json[?version=]`: the full manifest. Not owner-scoped: any authenticated caller (and a device token, see `device_scope.py`) may read any manifest.

### 3.3 What the router offers the planner

`_build_index(user_id)` (rebuilt on change events; `PluginManager._invalidate` is called on enable, disable, device enable, install/uninstall marks, reconcile and permission reports):

1. Built-in families: always offered, except families with `requires_user_enable` (agent, web_search, notes, maps, documents) which need the user's `user_plugins.is_enabled`.
2. Device/server-device plugins: the plugin id must be in the user's enabled set (`UserPluginRepository`) AND in the catalog with capabilities. Built-ins are excluded from this part.
3. Only ONLINE devices of the user count.
4. Per device, a plugin counts only if its `device_plugins` row has `is_installed AND enabled_on_device`. This is why a freshly installed version stays unavailable until enabled (CLAUDE.md: "DISABLED on that device until enabled"; `DevicePluginRepository.reconcile` inserts new rows with `enabled_on_device=False`).
5. The capability list comes from the manifest of the version INSTALLED on that device (`get_manifest(plugin_id, installed_version)`), so an old install never receives a newer capability. If the server no longer ships that version the device is skipped ("installed version unknown to server"); if the installed version is incompatible with the runtime or device app it is skipped with the reason.
6. Device-reported permissions (advisory): `not_allowed_on_device(manifest, install.permissions)` returns the plugin's TOP-LEVEL `permissions` (not per-capability ones) that the device reported as not allowed (`NOT_ALLOWED`); if any, that device is skipped with `permission not allowed on the device`. A permission the device never reported blocks nothing. Because the check is plugin-wide, one denied permission hides every capability of the plugin on that device (for example `camera` declares `camera`, `microphone` and `filesystem`: a denied microphone also hides `camera.capture`). Rules for reports are in [device_plugin_state.md](device_plugin_state.md).
7. Each surviving `(capability, device)` becomes a `CapabilityTarget` with a score (`_score`); skipped combinations are recorded per capability (`_rejection_store`) so `_diagnose` and `pai.causal` can explain why a capability is missing.

`describe_with_schema` then attaches, from the INSTALLED version's manifest: parameters, `requires_confirmation`, `retryable`, `task_type`, `timeout_seconds`, `confirmation_reason`, `precondition` and the output shape. If several plugins offer the same capability id with different result shapes (e.g. `files.list` from `files` and `files_server`), no output shape is declared for the plan and a `$ref` is checked at run time instead.

### 3.4 Same capability id in several plugins

`files.*` (`files`, `files_android`, `files_server`), `shell.exec` (`shell`, `shell_server`), `clipboard.*`, `app.*`, `audio.volume`, `media.control`, `notifications.send` (`desktop`, `phone`), and `computer.*` (Linux, Android) are declared by more than one plugin id. The router treats them as alternative targets of one capability and ranks devices; the plugin id is not part of the planner's vocabulary. See [plugin_catalogue.md](plugin_catalogue.md).

## 4. Implementation status

Implemented. Verified by running `tests/plugins` (408 passed with `tests/security/test_manifest_permissions_resolve.py`, 2026-12-11), in particular `test_plugin_versions.py` (`test_check_compatibility`, `test_registry_keeps_all_versions_and_picks_newest_usable`, `test_catalog_respects_device_app_version`, `test_update_available_with_changelog_and_capability_diff`, `test_update_blocked_by_old_app_offers_newest_runnable`, `test_router_offers_only_installed_version_capabilities`) and `test_device_permissions.py` (`test_capabilities_are_offered_only_if_the_device_says_allowed_or_says_nothing`, `test_diagnosis_names_only_the_devices_that_have_it_but_not_allowed`). The router's index build is owned and tested by module 01; `_build_index` was read for this document, not re-run in isolation.

## 5. Known limitations

- The `/plugins/catalog` response is one list per device and re-computes compatibility per device on every call (no caching).
- Updates only compare `parameters`; a change of `risk`, `requireConfirmation`, `permissions` or `outputSchema` between versions is not shown in the update diff, although a changed confirmation rule matters to the user.
- `GET /plugins/{id}/versions?device_id=` uses `getattr(device, "user_id", user_id) != user_id`, which passes when the device object has no `user_id` attribute (fails open); `_owned_device` in the same file uses `None` as default and fails closed. Needs verification whether any device object lacks the attribute.
- The `enabled_ids` gate is per USER and the install gate per DEVICE; there is no per-device "user enabled but device row missing" diagnosis beyond the skipped-combination list.
- `PluginManager.get_plugin_for_capability` (always `None`, `_catalog` is empty) and the registry's `_capability_registry` accessors are dead code and misleading.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
