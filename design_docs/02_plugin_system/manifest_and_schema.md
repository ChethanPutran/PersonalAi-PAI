# Manifest and Schema

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-004 |
| Title | Plugin manifest: model, JSON Schema, two-layer validation, permissions |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Verified (manifest model, schema parity, validation and permission resolution: tests run 2026-12-11) |
| Created / Updated | 2026-12-11 / 2026-12-15 |
| Version | 1.9 |
| Related | [plugin_architecture.md](plugin_architecture.md), [plugin_versioning_and_release.md](plugin_versioning_and_release.md), [plugin_catalogue.md](plugin_catalogue.md); `plugin_registry/README.md` (author guide, partly stale, see 5) |
| Implementation references | `src/pai/plugins/manifest.py` (`PluginManifest`), `manifest_models.py` (`CapabilitySpec`, `CapabilityParameter`, `ParametersSchema`, `PluginRuntime`, `Precondition`, `Changelog`, `PlatformSpec`), `manifest_enums.py`, `manifest_install.py` (`validate_dict`, `build_model`, `lint_manifest`, `load_manifest_file`, `load_manifest_directory`, `pai-validate-manifests`), `manifest.schema.json`, `manifest_info.py` (`PluginInfo`), `config_schema.py`, `src/pai/common/enums/permission.py` (`PermissionResource`, `RiskLevel`, `ConsentScope`), `src/pai/security/permissions/registry.py` |

## 2. Problem

The manifest is the source of truth for what a plugin may do and how dangerous each action is. It is read by the installer,
the planner (parameters, output shape), the security layer (risk, confirmation, permissions, preconditions) and the UI. A bad or
hostile manifest must be rejected before any binary is fetched, and two validators (schema and models) must never disagree.

## 3. Current implementation

### 3.1 Shape (top level)

Required: `schemaVersion` (int, 1..2 today), `id` (`^[a-z][a-z0-9._-]*$`), `name`, `version` (`X.Y.Z` per `pai.version.is_valid_version`), `author`, `license`, `type` (`native|kotlin|swift|python|javascript`), `runtime`, `capabilities` (at least one). Optional: `description`, `changelog` (`summary/features/fixes/breaking`), `platforms` (`{linux|android|...: {artifact, entrypoint?}}`), `architectures`, `deviceTypes`, `permissions` (list of `PermissionResource`), `dependencies` (pip), `postInstall` (list of argv lists), `metadata` (free form; `allowedRoots` / `allowedPrefixes` live here and are referenced by preconditions), `configSchema`.
`runtime`: `kind` (`server|device`), `nativeModule` (required, non-empty), `minPaiVersion`, `minAppVersion` (validated as versions).
Every model is `extra="forbid"` and frozen, except parameter schemas (`extra="allow"`, so unknown JSON-Schema keywords such as `format` survive for prompt building).

### 3.2 Capability fields (`CapabilitySpec`)

`id`, `description`, `risk` (low|medium|high|critical; when absent it is INFERRED: `requireConfirmation` + `precondition` = high, `requireConfirmation` alone = medium, else low), `requireConfirmation`, `confirmationReason`, `confirmationPreview`, `precondition` (`pathInRoots|commandPrefix|envPresent|consentFlag` + `field` + `allowedRootsRef`/`allowedPrefixesRef`), `permissions` (resources this capability uses), `retryable` (false = never auto re-sent), `controls` (pause/cancel behaviour), `taskType` (`one_shot|long_running|stream`; declared here, never taken from the LLM), `timeoutSeconds` (0..3600), `maxGrantScope` (can only make "remember my approval" stricter than the risk default), `sensitiveResult`, `outputSchema` (shape of the result, used by the planner's `$ref` checks), `parameters` (JSON-Schema subset: object with `properties`, `required`, nested types, `enum`, `pattern`, `minimum/maximum`, `minLength/maxLength`, `default`, `sensitive`, `x-pai-kind: file` for parameters that name a file on the executing device, and `askIfUnspecified: true` for a value the user must choose, such as a camera lens: a plan that leaves it out becomes a question instead of using `default`, which stays the plugin's run-time fallback). Semantic checks: `required` must be a subset of `properties` (recursively), `array` needs `items`, duplicate capability ids are rejected, `runtime.kind=server` requires `deviceTypes` to contain `server` and `device` forbids it. Also `postconditions` (up to 20 deterministic checks on the RESULT, run by the backend after the device reports success: `not_empty`, `has_field`, `min_items` (`n`), `one_of` (`values`), `contains` (`text`); each has an optional JSON-pointer `path` and a `message` shown on failure; no regular expressions on purpose; a failed check fails the task as `verification_failed`, see [PAI-ORCH-021](../01_orchestration/execution_engine/task_verification.md)) and `sideEffects` (`none` | `idempotent` | `reversible` | `irreversible`; `irreversible` means an unknown outcome, such as a timeout, is never retried automatically; undeclared = unchanged behaviour) and `needsGpu` (boolean, default false: where `orchestration.resource_routing` is `on`, devices that report a free GPU are preferred for this capability and devices that report none are penalized, see [PAI-ORCH-016](../01_orchestration/resource_aware_routing.md)).

### 3.3 Two validation layers

`load_manifest_file(path)` = layer 1 `Draft202012Validator` over `manifest.schema.json` (reports every path/message at once, `ManifestError`) then layer 2 `PluginManifest.model_validate` (semantic rules; also rejects `schemaVersion` above `MANIFEST_SCHEMA_MAX`). `tests/plugins/test_manifest_schema.py` keeps them equal: same fields, same required set, same enums (`DevicePlatform`, `DeviceArchitecture`, `DeviceType`, `PermissionResource`, `RiskLevel`, `ConsentScope`, `TaskType`, `CancelMode`, `PluginLanguage`, `PreconditionType`, `RuntimeKind`), same strictness, and all 62 real manifests pass both. `pai-validate-manifests <path>...` is the CLI (needs at least one path; with none it prints usage and exits 2); it lints files AND directories (`lint_manifest`: array without `items`, object without `properties` unless its `additionalProperties` declares a `type`, a map with typed values; ISS-0346) and exits 1 on a schema error or a NEW lint finding; `--lint-baseline FILE` lists the findings of already released manifests (`plugin_registry/lint_baseline.json`; empty since 2026-12-15, ISS-0346: the browser `fields` findings were maps with typed values; ISS-0297) so only new ones fail. `plugin_registry/tests/install_plugin_manifest.sh` wraps the same checks, and `.github/workflows/plugin-manifests.yml` runs them in CI together with packaging and `pytest plugin_registry/tests`. Registry tests live in `plugin_registry/tests/`: `registry/` over every manifest (layout, version == folder, id, platform and device types, schemaVersion in range and never decreasing, `changelog.summary`, artifact files, Python artifacts parsed for dispatch / imports / dependencies, risk and confirmation, the tools) and `plugins/<plugin_id>/` per plugin. Run: `.venv/bin/python -m pytest plugin_registry/tests -q`.

### 3.4 Permissions

- Two places declare permissions: top-level `permissions` (what the plugin as a whole needs; used by device permission reports and the router's `not_allowed_on_device`) and per-capability `permissions` (used by authorization).
- `tests/security/test_manifest_permissions_resolve.py` checks every capability-level resource of every shipped manifest resolves to a registered permission declaration whose first action is known to the role policy, and is a `PermissionResource`; otherwise the capability would be denied for everyone. It does NOT check top-level `permissions`, and it does not check that a capability that needs a permission declares one (see the catalogue: `browser` declares none at either level; `computer.apps.launch` declares none on purpose).
- `system` must not be used for plugins (it maps to `system.execute`, CRITICAL, hard-denied: CLAUDE.md). Server plugins use `server` and `process`.

### 3.5 Per-device settings schema (`configSchema`)

Used by `files`, `files_server`, `git_server`. A JSON-Schema subset validated server-side by `config_schema.py` regardless of client: types `string` (enum, maxLength, pattern), `boolean`, `integer|number` (min/max), `array` of strings (max 200 items; `x-pai.widget: paths` normalises to absolute, no `..`, de-duplicated). Unknown keys are rejected; `null` resets a key to its default. Stored per (device, plugin); see [device_plugin_state.md](device_plugin_state.md).

### 3.6 Catalog projection

`PluginManifest.to_info` -> `PluginInfo`: display only (no schemas), carries `runtimeKind`, `runtimeSpec`, capability ids, `requiresConfirmation` (any capability), `packageUrl/checksum/size`, `builtin`, `compatible`/`incompatibleReason`. `manifest.json` is served in full at `GET /plugins/{id}/manifest.json`.

## 4. Implementation status

Verified for the validation stack. `.venv/bin/python -m pytest tests/plugins tests/security/test_manifest_permissions_resolve.py -q -p no:cacheprovider` -> 408 passed (2026-12-11), including 136 collected cases in `test_manifest_schema.py`, 73 in `test_manifests_and_device_enums.py`. `.venv/bin/pai-validate-manifests plugin_registry/plugins` printed OK for all 62 manifests; `pai-sync-versions` reported the schema range 1-2 in sync.

## 5. Known limitations

- **`schemaVersion` 2 has no encoded meaning.** The range is checked, but nothing in the models or schema differs between 1 and 2 (the seven Python server plugins and every `browser` version use 2; native/Kotlin plugins use 1). The reason for the bump is not documented in the code read (needs verification with the owner).
- **`manifest_keys.py` is dead and wrong** (`K.Cap.REQUIRE_CONFIRMATION = "require_Confirmation"`); the file's docstring says never to write literals, and no code imports it. Delete or fix.
- **`plugin_registry/README.md` is stale in places.** Its quick start places `manifest.json` at `<id>/1.0.0/manifest.json` with artifact `server/hello_plugin.py` and platform `linux`; section 2 shows the library next to the manifest and claims "two supported layouts" but shows one. The code requires `<id>/<version>/<platform>/manifest.json` and artifacts in `<platform>/artifact/` (`PluginPackager._collect_artifacts`; the example would be skipped with a warning at discovery). The validation, version-control and release sections match the code.
- **Manifest parameter names versus plugin code can drift and nothing checks it**: `browser` 1.0.6 declares `waitUntil`, `submitSelector`, `startUrl` but its code reads `wait_until`, `submit_selector`, `start_url` ([browser_plugin.md](browser_plugin.md)). The shipped `files_server`/`shell_server` tests do check manifest against code for their own plugins (`test_the_manifest_whitelist_matches_the_code`, `test_it_offers_the_desktop_files_capabilities_with_the_same_confirmation_rules_and_more`); there is no generic conformance test.
- **Native plugins deliver every value as text (fixed for new versions by ABI v2, [PAI-PLG-016](native_abi_v2.md), ISS-0308: `camera` 1.0.8, `computer_control` linux 1.0.4, `desktop` 1.2.4, `files` 1.2.5, `input` 1.0.2, `screen` 1.1.3, `shell` 1.0.3 declare and return real types; the older versions below stay as released).** The C ABI v1 carries strings only and the app turns just `ok` into a boolean (`frontend/lib/plugins/plugin_service.dart`), so the `outputSchema` added in 2026-12 for native plugins (`input`, `desktop`, `files` write/delete/copy/move) declares text fields (`ok` boolean, the rest string). The older native schemas (`files` 10 capabilities, `camera_linux` capture/record) declare integer/boolean fields that arrive as text; they are released and immutable and are kept (registry tests read them through `native_kit.coerce_to_schema`). ISS-0304.
- `lint_manifest` array-without-`items` branch can never fire (the model already rejects it).
- Risk is mostly inferred: 273 of the 361 capability entries across all 62 manifests have no explicit `risk` (it comes from `requireConfirmation` and `precondition`), so a review of risk is implicit in two booleans. A capability with `requireConfirmation: false` and no `risk` is silently `low` even if it reads sensitive data (see the catalogue).
- `PluginManifest.from_dict` is described as a "legacy-shaped entry point kept for compatibility"; callers were not enumerated.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
| 2026-12-12 | 1.1 | Capabilities may declare `postconditions` and `sideEffects` (models and schema changed together) | PAI-ORCH-021, ISS-0237 |
| 2026-12-12 | 1.2 | Capabilities may declare `needsGpu` | ISS-0245 |
| 2026-12-13 | 1.3 | Capabilities may declare `minMemoryMb` (integer MiB, 1 to 1048576; models and schema changed together) | ISS-0261 |
| 2026-12-13 | 1.4 | Capabilities may declare `undoHint` (one sentence, 1 to 300 chars; models and schema changed together) | ISS-0265 |
| 2026-12-15 | 1.5 | Parameter `askIfUnspecified` documented (an open keyword the parameter schema already accepts, used by the Android camera since 1.0.3; read by the prompt only until now) and enforced by the planner. Not typed in `manifest_models` / `manifest.schema.json`: that would change the manifest structure and need `manifest_schema_max` 4 | ISS-0332 |
| 2026-12-13 | 1.5 | Capabilities may declare `resources` (`param`, `kind: path`, `mode`, `recursive`, `recursiveParam`; models and schema changed together) | ISS-0267 |
| 2026-12-14 | 1.6 | Directory walks lint and the CLI fails on new lint findings (`--lint-baseline`); registry-wide structure/conformance tests in `plugin_registry/tests`; `schemaVersion` 1 vs 2 left open (ISS-0296) | registry test request, ISS-0297 |
| 2026-12-15 | 1.9 | `lint_manifest` accepts an object whose `additionalProperties` declares a `type` (a map with typed values); `lint_baseline.json` emptied (the three browser `fields` findings) | ISS-0346 |
| 2026-12-15 | 1.8 | `schemaVersion` 4: a capability may list `unsupported` parameters (names of its shared contract, `plugin_registry/contracts/<family>.json`, that this platform does not accept; never also declared; models and schema changed together, `manifest_schema_max` 4, structure lock v4). The backend refuses `unsupported` below schemaVersion 4; the device agent (`pai_device.plugins.unsupported_parameters`) and the app (`PluginCapability.unsupportedIn`, `CapabilityDispatcher`, `PluginService`) answer a call that uses one with `unsupported_parameter` before the plugin runs | PAI-ORCH-034 4.7, ISS-0323 |
| 2026-12-14 | 1.7 | Every capability of the newest version of every plugin declares an `outputSchema` (30 added in `input` 1.0.1, `desktop` 1.2.3, `files` 1.2.3 for desktop and Android, `files_server` 1.1.7, `camera_linux` 1.0.6); `plugin_registry/tests/registry/test_registry_output_schemas.py` keeps it so | ISS-0304 |

## Undo hint (ISS-0265)

`undoHint` is the manifest author's one-sentence answer to "how do I undo this?" ("Delete the file it created."). It is text for the user:
nothing runs it and the model does not write it. `TaskOrchestrator._add_undo_hints` uses it only when a step of a request FAILED: every
completed step of the same request whose capability declares one is listed in the result's `undo` and appended to the first failed step's
`hint`, which the reply is told to report ("Steps that already ran were not undone: ..."). Built-ins and capabilities without the field add
nothing; a lookup error is swallowed so a reply is never lost. No plugin declares one yet; add it where a capability's `sideEffects` is
`reversible`. Tests: `tests/orchestration/test_undo_hint.py`.

## Manifest format gate and naming rule (2026-12-14)

**`schemaVersion` is the manifest STRUCTURE version.** Change the structure, raise `[tool.pai.versions].manifest_schema_max`; every reader must refuse a manifest above what it understands. `pai-sync-versions` writes the number to every copy: `src/pai/version.py`, `manifest.schema.json`, `device/src/pai_device/manifest_schema.py` (`MANIFEST_SCHEMA_MAX`) and `frontend/lib/core/app_version.dart` (`kManifestSchemaMax`); `pai-sync-versions` (and its test) fail on drift.

| Reader | Check |
|---|---|
| Backend | `PluginManifest` validator + `check_compatibility` (`schema_unsupported`); the catalog shows `compatible`/`incompatibleReason` |
| App | `PluginInfo.fromJson` marks a manifest above `kManifestSchemaMax` incompatible (even when the server says compatible); `PluginManager.install` already refuses incompatible plugins |
| Device agent | `check_manifest_schema` in `_install_plugin` (before download), `DevicePluginManager.install` and `load_existing` (skipped with a warning); the operation fails with code `schema_unsupported` |

**`unsupported` (schemaVersion 4, PAI-ORCH-034 4.7).** One capability id offered by several plugins has ONE contract (`plugin_registry/contracts/<family>.json`: parameter name -> type, result path -> type, `always` = result fields every platform declares). A platform that cannot honour a contract parameter lists it in the capability's `unsupported` list instead of leaving it out or renaming it; the manifest validator refuses a name that is also declared, and refuses the list below schemaVersion 4 (an older reader would ignore it). The device agent and the app refuse a call that uses a listed parameter with `unsupported_parameter` (message names the parameters, hint says to leave them out or use another device) before the plugin runs. Checked by `plugin_registry/tests/registry/test_registry_shared_contracts.py` (every listed name is a contract parameter, schemaVersion >= 4). The planner sees such a parameter marked `only with <plugin ids>` (`planning/parameter_contract.py`, unchanged).

**Naming rule (owner decision):** capability ids (`plugin.action_name`) and parameter names, at any depth, are snake_case segments `[a-z][a-z0-9]*(_[a-z0-9]+)*`. Released versions are immutable, so the names that predate the rule are listed in `plugin_registry/tests/test_manifest_naming.py` (strict: may not grow, entries must be removed when they disappear): the camelCase parameters that remain (`outputPath`, `timeoutMs`, `durationMs`, ... in the native plugins only). Only the NEWEST version of each `<folder>/<platform>` is judged (an older release is superseded history), so `browser.fillForm`, `startUrl`, `submitSelector`, `waitUntil` (`browser_linux` 1.0.8 is snake_case, the code still accepts the old names) and `files_server`'s `maxBytes` (1.1.8) left the list. The Kotlin renames are done in `camera_android` 1.0.7, `files_android` 1.2.4 and `location` 1.0.3 (rebuilt `plugin.dex`, old names kept as aliases by `LegacyNames.kt`; ISS-0312). Built-ins follow the rule too (`tests/orchestration/test_builtin_quality.py`). The path resolver treats `output_path` like `outputPath` (`PATH_KEYS`, `PATH_PARAMETERS`).

Known limitations: the Dart tests were not run in this session (no Flutter SDK); a legacy name is renamed only in a new plugin version.


### Manifest gap fixes (ISS-0307)

- **Confirmation reasons.** Every capability that asks first (declared `requireConfirmation`, or HIGH risk in the declaration or the risk registry) must carry a `confirmationReason`. Standing test: `tests/plugins/test_registry_risk_and_permissions.py::test_every_capability_that_asks_first_says_why`, all plugins, newest version per `<folder>/<platform>`; the native `files` plugin's gaps are in `tests/plugins/registry_confirmation_reason_known_gaps.json` (shrink only). Fixed in new versions: `docker_server` 1.0.1 (5), `files_server` 1.1.8 (10), `git_server` 1.0.2 (3), `system_server` 1.0.1 (3).
- **Filesystem permission.** `system_server` 1.0.1 declares `filesystem` on `system.disk` (path parameter). Still open (native): `desktop` `audio.play` and `screen` `screen.capture` (`registry_risk_known_gaps.json`, now judged on the newest version only).
- **`computer_control_android` 1.0.3**: every `outputSchema` declared `ok` (and `ready`, `truncated`) as a string while the plugin returns booleans; corrected from the Kotlin source. `computer_control_linux` 1.0.2 (native) has the same defect.
- **Standalone tests for the Kotlin plugins** (`plugin_registry/tests/kotlin_kit.py`, `tests/plugins/{camera_android,computer_control_android,contacts,device_info,location,phone}`): the manifest is held to the Kotlin sources (declared capabilities, dispatch branches, parameters read and not declared, result keys built, failure codes, limits compared with the rules constants). The behaviour itself is covered by the JVM tests next to each plugin, which CI here does not run (no Android SDK). `docker.start` has real tests (`docker_server/test_docker_start.py`).
- Known limitation: the legacy camelCase parameters of the Kotlin plugins were not renamed, because their `plugin.dex` is committed and cannot be rebuilt without the Android SDK.

### Kotlin parameter names in snake_case (ISS-0312)

- `camera_android` 1.0.7 (`output_path`, `max_dimension`, `duration_ms`, `save_to_gallery`), `files_android` 1.2.4 (`max_bytes`, `create_dirs`), `location` 1.0.3 (`timeout_ms`). Each ships a rebuilt `artifact/plugin.dex`; each Kotlin plugin applies `LegacyNames.apply(rawParams)` first, so the camelCase names of an older plan still work (the snake_case name wins when both are sent).
- Rebuild: Android SDK at `/data2/chethan/tools/android-sdk` (cmdline-tools, `platforms;android-35`, `build-tools;34.0.0`), `ANDROID_HOME` set, `./gradlew test` in the plugin's `android/` folder, then `scripts/build_plugin.sh <dir> <version>` (writes `artifact/plugin.dex`). The registry computes the artifact checksum when it serves it; the manifest has no hash field.
- Tests: JVM unit tests in each plugin (`LegacyNames`), `plugin_registry/tests/plugins/{camera_android,files_android,location}`, `test_manifest_naming.py` (the three plugins left the legacy list).
