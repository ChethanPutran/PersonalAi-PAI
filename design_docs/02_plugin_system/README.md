# 02 Plugin system

| Field | Value |
|---|---|
| Document ID | PAI-PLG-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read; `.venv/bin/python -m pytest tests/plugins tests/security/test_manifest_permissions_resolve.py -q -p no:cacheprovider`: 408 passed; `pai-validate-manifests plugin_registry/plugins`: 62 manifests OK; `pai-check-plugin-versions` and `pai-sync-versions`: OK) |

## Responsibilities

Describes what a plugin is (a versioned, declarative manifest plus a per-platform artifact), keeps the registry of every shipped
version, decides which version a device can run, tracks per-user authorization and per-device install/enable state, runs
remote install/uninstall as tracked operations, holds per-device settings and reported permissions, and ships the 17 plugin
folders (20 manifest ids) in `plugin_registry/plugins`.

It does **not**: run a plugin (the device agent does, see device management; the backend never imports a plugin artifact),
decide who may use a capability (security), choose a device for a task (orchestration; the router reads this module's state), or
own the backend's built-in families (module 12).

## Packages and trees

| Path | Role |
|---|---|
| `src/pai/plugins/` | `PluginManager`, `PluginRegistry`, manifest models/schema/validation, `PluginPackager`, artifact stores, `PluginOperations`, update info, config schema, version policy and release tooling |
| `src/pai/plugins/manifest.schema.json` | JSON Schema mirror of `manifest_models.py` (kept equal by a test) |
| `src/pai/api/routes/plugins.py` | `/plugins/*` HTTP API (catalog, install, operations, reports, enable, config) |
| `src/pai/storage/repositories/{plugin,device_plugin}.py`, `storage/models.py` | `user_plugins`, `device_plugins`, `plugin_operations` tables |
| `src/pai/version.py` | runtime/schema/app versions and `check_compatibility` |
| `plugin_registry/plugins/<folder>/<version>/<platform>/` | manifests and artifacts (62 manifests) |
| `plugin_registry/interface/`, `shared/`, `tests/`, `tools/` | plugin contract (Python, C ABI, Kotlin), shared C++ helpers, contract/ABI/packaging tests, developer tools |
| `scripts/bump_plugin.py`, `.github/workflows/{plugin-manifests,versions,release-plugin}.yml` | bump and release tooling |

## Documents

| Document | ID | Scope | Design status | Implementation |
|---|---|---|---|---|
| [plugin_architecture.md](plugin_architecture.md) | PAI-PLG-001 | Manifest, artifact, registry, manager, stores, dead code | Approved (as built) | Implemented |
| [capability_discovery.md](capability_discovery.md) | PAI-PLG-002 | Catalog queries, compatibility, what the router offers | Approved (as built) | Implemented |
| [plugin_lifecycle.md](plugin_lifecycle.md) | PAI-PLG-003 | Shipped, user-enabled, installed, device-enabled, updated, removed | Approved (as built) | Partially Implemented |
| [manifest_and_schema.md](manifest_and_schema.md) | PAI-PLG-004 | Manifest fields, two validation layers, permissions, `configSchema` | Approved (as built) | Verified |
| [plugin_versioning_and_release.md](plugin_versioning_and_release.md) | PAI-PLG-005 | Version policy, immutability, release workflow, bump script | Approved (as built) | Partially Implemented |
| [remote_install_operations.md](remote_install_operations.md) | PAI-PLG-006 | Tracked install/uninstall operations, queue, watchdog | Approved (as built) | Implemented (tracker Verified) |
| [device_plugin_state.md](device_plugin_state.md) | PAI-PLG-007 | Reconcile, permission reports, per-device settings enforcement | Approved (as built) | Implemented |
| [plugin_catalogue.md](plugin_catalogue.md) | PAI-PLG-008 | The 17 folders / 20 ids: targets, capabilities, permissions, tests | Approved (as built) | Implemented |
| [files_plugins.md](files_plugins.md) | PAI-PLG-009 | `files`, `files_android`, `files_server` | Approved (as built) | Implemented |
| [shell_plugins.md](shell_plugins.md) | PAI-PLG-010 | `shell`, `shell_server`, whitelist and preconditions | Approved (as built) | Partially Implemented |
| [browser_plugin.md](browser_plugin.md) | PAI-PLG-011 | `browser_linux` | Approved (as built) | Partially Implemented |
| [computer_control_plugin.md](computer_control_plugin.md) | PAI-PLG-012 | `computer_control_linux` / `_android` | Approved (as built) | Implemented |
| [admin_plugin_lab.md](admin_plugin_lab.md) | PAI-PLG-014 | Dev-only admin Plugin Lab: full manifest view, manual capability test, LLM test | Approved | Implemented |
| [file_path_resolution.md](file_path_resolution.md) | PAI-PLG-015 | Resolve folder names and aliases (Downloads, Documents, root) to absolute device paths | Proposed | Partially Implemented |
| [native_abi_v2.md](native_abi_v2.md) | PAI-PLG-016 | Native C ABI v2: typed JSON in and out, binary blobs, v1 dropped | Approved | Partially Implemented |
| [admin_plugin_policies.md](admin_plugin_policies.md) | PAI-PLG-017 | Admin plugin policies: "Enabled for new users" and "Ask before each use" | Implemented | Implemented |
| [linux_location_device_info.md](linux_location_device_info.md) | PAI-PLG-018 | `location.get` and `device.info` on Linux desktops (XDG Location portal, kernel files), same contract as Android | Implemented | Implemented |
| [integrations_mcp.md](integrations_mcp.md) | PAI-PLG-019 | Outside accounts over MCP: Google, GitHub, YouTube, Microsoft, custom servers; OAuth, tool effects and approvals, app and web screens | Approved | Phases 1 to 4 and YouTube built, not tried with real accounts |
| [server_plugin_adversarial_tests.md](server_plugin_adversarial_tests.md) | PAI-PLG-013 | Adversarial run of `files_server`, `shell_server`, `git_server`, `docker_server`, `system_server`; `browser` read | Audit record | Verified by running (findings open) |

Not documented separately (covered in the catalogue): `camera`, `contacts`, `desktop`, `device_info`, `input`, `location`,
`phone`, `screen`. `docker_server`, `git_server` and `system_server` are covered only by the adversarial record in
[server_plugin_adversarial_tests.md](server_plugin_adversarial_tests.md) (PAI-PLG-013). Their behaviour lives in the plugin code and in
`plugin_registry/interface/CONTRACT.md`; none of them was read beyond manifests, except through the tests listed in the catalogue.

## Related ADRs

None yet. Candidates: "the backend never imports a plugin artifact; every artifact plugin runs on a device" (stated in CLAUDE.md and
`CapabilityRouter._executor_for`), and "released plugin versions are immutable" (CLAUDE.md) versus the current working agreement
that they may be edited in place during development ([plugin_versioning_and_release.md](plugin_versioning_and_release.md)).
Related existing ADRs: none of ADR-0001 to ADR-0004 concerns plugins.

## Cross-module dependencies

Orchestration (`CapabilityRouter` builds the planner's capability index from this module's state; see
[capability routing](../01_orchestration/capability_routing.md)), security (authorization, remote-access switches, consent, risk
registry, device-scoped tokens), device management (WebSocket delivery of install commands, the device agent that downloads, verifies and
runs artifacts), storage (three tables), observability (manifest-declared sensitive fields), built-in plugins (module 12) and agents (computer control).

## Known gaps (module level)

Findings from the 2026-12-11 audit. "Confirmed" = shown by reading the code (and, where noted, by running it); "needs
verification" = plausible but not demonstrated.

| # | Type | Severity | Finding | Evidence | Status |
|---|---|---|---|---|---|
| 1 | bug | high | `browser_linux` manifest parameters (`waitUntil`, `submitSelector`, `startUrl`, step kinds, `ms`) do not match the code (`wait_until`, `submit_selector`, `start_url`, `seconds`): `browser.book` raises `KeyError`, forms are never submitted | `plugin_registry/plugins/browser/1.0.6/linux/manifest.json` vs `artifact/browser_plugin.py:110,160,222,226` | confirmed by reading; [browser_plugin.md](browser_plugin.md) |
| 2 | mismatch (CLAUDE.md) | medium | CLAUDE.md says the shell whitelist is enforced "at plan validation time"; no live backend caller exists (`_check_precondition` unused and compares `command_prefix` not `commandPrefix`; `PluginGuard.check` unused and calls a missing `lookup_capability`); `pathInRoots` etc. likewise | `src/pai/planning/goal_decomposer.py:866`, `src/pai/security/guards/plugin_guard.py:122`, `src/pai/plugins/manager.py` (no `lookup_capability`) | confirmed; [shell_plugins.md](shell_plugins.md) |
| 3 | bug | medium | `POST /plugins/system/reload` calls `_on_initialize`, which runs `PluginOperations.start()` and fails every in-flight install as `server_restarted`; does not invalidate the router; returns `plugin_count: 0` | `src/pai/api/routes/plugins.py:784-790`, `src/pai/plugins/manager.py:47-69`, `operations.py` `start` | confirmed by reading |
| 4 | gap (security) | medium | `POST /plugins/device/{device_id}/reconcile` has no user, ownership or device-scope check in the route (siblings `permissions`, `installed`, `report-*` do) | `src/pai/api/routes/plugins.py:282-296` | route-level gap confirmed; exploitability needs verification |
| 5 | bug | low | `GET /plugins` always returns an empty list (filters `UserPluginModel` by row id `p.id` against a map keyed by plugin id); returns raw ORM rows | `src/pai/plugins/manager.py:list_user_plugins`, `routes/plugins.py:303` | confirmed by reading |
| 6 | bug (fixed 2026-12-14) | low | `scripts/bump_plugin.py` WAS broken for the real layout (default registry `plugin_registry`, reads `<version>/manifest.json` instead of `<platform>/manifest.json`); CLAUDE.md and `check_released` direct people to it | `scripts/bump_plugin.py` (`--registry` default, `manifest_path`) | confirmed by running it on a copy |
| 7 | bug | low | `PluginManager._catalog` is never filled: `get_status()` reports `plugin_count: 0`, `get_plugin_for_capability` always `None` | `src/pai/plugins/manager.py:41,159,663` | confirmed |
| 8 | debt | low | Dead code: `plugins/base.py` (`BasePlugin`), `plugins/manifest_keys.py` (also wrong key `require_Confirmation`), registry capability accessors, `get_plugin_by_name`, `build_install_request`, `agents/base.py:69` `execute_plugin` | grep over `src/`, `tests/` | confirmed |
| 9 | doc | low | `plugin_registry/README.md` quick start and layout section describe an older layout (`<id>/<version>/manifest.json`, artifact beside the manifest, `server/` folder) | `plugin_registry/README.md:76,80-94` vs `packager.py` `_collect_artifacts` | confirmed |
| 10 | gap | medium | `browser_linux` has no permission declaration and no URL scheme/private-address policy; persistent shared cookie jar in `/tmp` (`user_id` defaults to `default`) | `browser_plugin.py:100,213` | policy gap confirmed; user_id injection needs verification |
| 11 | gap | low | No manifest declares `sensitive` / `sensitiveResult`; built-in masking covers only 8 capability ids, not `files.read_many|grep|diff`, `computer.observe`, `screen.capture`, `location.get`, `shell.exec` output | `src/pai/observability/sensitive.py:DEFAULTS` | confirmed; whether trace files keep these results needs verification |
| 12 | gap | low | `_device_path_policy` returns `None` on any lookup exception, so the owner's `readOnly`/`deniedPaths` drop out of the SERVER check (device still enforces) | `src/pai/security/manager.py:_device_path_policy` | needs verification of intent |
| 13 | debt | low | Superseded operation: no notification, no queue release, a running superseded install does not block the new one | `src/pai/plugins/operations.py` `create` | confirmed by reading; device behaviour needs verification |
| 14 | gap | low | `disable` with a `device_id` also disables the plugin for the user on all devices; uninstall flips `enabled_on_device` before the device confirms and records the newest version; no audit for uninstall/enable/disable | `routes/plugins.py:520-560,708-780` | confirmed by reading; intent needs product confirmation |
| 15 | mismatch (process) | low | CLAUDE.md states plugin versions are immutable; the owner's working agreement (memory note) allows in-place edits in development while `pai-check-plugin-versions` still enforces it | CLAUDE.md "Versioning"; CI `versions.yml` | confirmed, policy decision |
| 16 | mismatch (CLAUDE.md) | low | CLAUDE.md lists `.venv/bin/pai-validate-manifests` as a command; it needs at least one path argument (usage error otherwise) | `src/pai/plugins/manifest_install.py:_main` | confirmed |
| 17 | debt | low | Identical binaries committed per patch version (48 `.so`/`.dex`, 53 MB tree); `shell` 1.0.0 to 1.0.2, `desktop` 1.2.0 to 1.2.2, all `computer_control` versions are byte-identical | `plugin_registry/plugins` sha256 | confirmed |
| 18 | gap | low | Untested: `pai/plugins/release.py`, `PluginManager` enable/disable/status, `install`/`uninstall`/`reconcile` routes (in `tests/plugins`), native `shell`, `camera`, `browser` actions | `tests/plugins/` | confirmed |
| 19 | doc | low | `schemaVersion: 2` is used by every Python server plugin but nothing in code distinguishes it from 1 | `manifest_models.py`, `version.py` | needs verification with the owner |
| 20 | bug | low | `CapabilityResolver.get_status` puts an un-awaited coroutine (`plugin_manager.get_status(...)`) into its result (module 01 file) | `src/pai/orchestration/capability_resolver.py:62` | needs verification (is it called?) |

## Next steps

Fix items 1, 3 and 4 first (user-visible or security relevant), then 2 (either implement the plan-time check or correct CLAUDE.md),
then add a manifest-versus-code parameter conformance test for Python plugins (would have caught item 1). Register the documents in
[INDEX.md](../INDEX.md) and the issues in [ISSUES.md](../ISSUES.md) (done by the lead, not in this pass).

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audited: placeholders replaced, feature documents PAI-PLG-004 to PAI-PLG-012 added, gaps recorded |
