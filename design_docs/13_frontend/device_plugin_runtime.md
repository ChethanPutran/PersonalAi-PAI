# Device Plugin Runtime (Dart and Android/Linux native)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-003 |
| Title | Device Plugin Runtime (Dart and Android/Linux native) |
| Module | [13 Frontend](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (Dart side read; native side read at structure level, never run) |
| Owner | Frontend |
| Created / Updated | 2026-12-11 / 2026-12-23 |
| Version | 1.2 |
| Related Documents | [README](README.md) |
| Related ADRs | none yet |
| Implementation References | `lib/plugins/` (26 files, 6.8k lines), `lib/device/remote_access.dart`, `android/app/src/main/kotlin/.../agent/`, `android/app/src/main/cpp/`, `linux/runner/agent/`, `plugin_registry/interface/c/pai_plugin_abi.h` |

## 2. Problem Statement

A device must install plugins from the backend catalog, check their integrity, ask for OS permissions, enable them and
run their capabilities when the backend sends `invoke`, while honoring the owner's remote-access switches.

## 3. Current Implementation

### 3.1 Dart layers (`lib/plugins/ReadMe.md` matches the code)

| Class | File (lines) | Role |
|---|---|---|
| `PluginManager` | `plugin_manager.dart` (1470) | Catalog, UI install state, remote operations, capability config |
| `PluginService` | `plugin_service.dart` (1059) | Local install/uninstall/enable/disable, manifest load, rollback on failure (`:268`) |
| `PluginInstaller` | `plugin_installer.dart` (891) | Download, **SHA-256 check** (`:241-312`; a missing checksum is an error), unpack |
| `PluginRegistry` | `plugin_registry.dart` | Installed `DevicePlugin`s, enabled set, capability resolution |
| `CapabilityDispatcher` | `capability_dispatcher.dart` (236) | Resolve capability to plugin, load module, invoke |
| `PluginCommandRouter` / `PluginCommandHandler` / `RemoteLifecycle` | `plugin_command_*.dart`, `remote_lifecycle.dart` | `plugin.install|uninstall|enable|disable` commands from the backend, `plugin.progress` frames |
| `ReconcileGate`, `PermissionReporter`, `permissions/` | | Sync with `POST /plugins/device/{id}/...`; report per-plugin permission state; labels and consent dialog data |
| `BuiltinPluginsController` | `builtin_plugins.dart` | The per-user switches for backend built-ins (agent, web_search, notes, ...) |

Remote install flow: command `plugin.install {plugin_id, version, config}` -> `PluginService.install(onPermissionConsent)` -> result frame; progress is reported as the states of the backend's operation model (`models/plugin_operation.dart`). A freshly installed version is disabled until `plugin.enable` (consistent with CLAUDE.md "DISABLED until enabled"; enable asks for permissions through `onPermissionConsent`).

Remote switches: `RemoteAccess{install, invoke}` parsed from the `connected` frame and `device.remote_access` frames or REST (`remote_access.dart:16-22`); `isRemoteSource` treats a missing/other `source_device_id` as remote (`:45-49`), so the invoke gate fails closed. `remoteInvokeRefusal` is called at `device_connection_service.dart:502`. This matches the CLAUDE.md "device re-checks on its own side" claim (**confirmed**, install side not traced to a call site in this pass: needs verification).

### 3.2 Native bridge

- One Flutter `MethodChannel('pai/plugin_runtime')` (`plugins/runtime/plugin_runtime.dart`) with `loadNativeModule`, `invoke`, unload, permission and "All files access" calls. `wireLanguage()` normalizes `PluginLanguage.kotlin` to `kotlin` (a past bug, `plugin_runtime.dart:6-13`).
- **Android** (Kotlin, 1865 lines in `android/app/src/main/kotlin/com/example/pai_mobile/`): `MainActivity` registers `PluginChannel`, the overlay channel and `UpdateInstaller`. Plugin classes live in package `com.pai.agent.*` although the directory is `com/example/pai_mobile/...` (legal in Kotlin, confusing). `PluginManager.invoke` refuses an unknown module, an unsupported capability, and a missing OS permission before calling the module, and catches `Throwable`. `KotlinPluginLoader` loads a plugin DEX with `DexClassLoader` (parent = host loader) and makes the dex read-only first (Android 14 rule). `CAbiPluginModule` wraps a native handle; `native_loader.cpp` (219 lines) `dlopen`s the `.so`, resolves `pai_plugin_module_create/destroy`, and rejects an `abi_version` other than `PAI_PLUGIN_ABI_VERSION` (1).
- **Linux**: the same channel name is implemented in C++ at `linux/runner/agent/bridge/plugin_channel.cc` (`:437`), with `permissions/` and `plugins/` subfolders (read only to the extent of the channel name).
- Plugin code is trusted after the SHA-256 check; the manifest hash comes from the backend, there is no on-device signature check (the update path, below, does verify Ed25519).

### 3.3 App self-update (Android)

`lib/updates/` (10 files, 2.4k lines) with its own `README.md`: signed manifest (`update_verifier.dart`, Ed25519 via `ed25519_edwards`), policy, https download with host allow-list, resume and sha256, Kotlin `UpdateInstaller` (455 lines, PackageInstaller). Wire vectors are shared with the Python updater (`test/updates/vectors.json`). Only the README and file headers were read: crypto rules not re-verified here (module 03 covers the Python side).

## 4. Known Limitations

- Per-account storage (1.2) separates what the app keeps; the operating system's own permission grants (camera,
  microphone, all-files access) are per app, so a permission one account granted is already granted for the next.
- A Kotlin plugin's cache from before 1.2 (`cacheDir/plugins/<plugin>`) is left behind, not moved (it is a cache).

- Android `.so`/DEX plugins run in the app process with no sandbox; trust rests on the checksum from the catalog and on the user's permission grants.
- Linux native runner and Android Kotlin code were not built or run in this audit.
- `lib/plugins/plugin_manager.dart` (1470) and `plugin_service.dart` (1059) are large and mix UI state with lifecycle.

## 5. Tests

`flutter test test/plugins test/device` (part of the run in [testing_and_goldens.md](testing_and_goldens.md)): all `test/plugins` and `test/device` tests passed. `test/updates`, `test/permissions`, `test/plugin_settings` not run. No Kotlin tests exist under `frontend/android`; the only native test found is `linux/runner/agent/permissions/permission_manager_test.cc` (not built or run here).

## 5.1 Deep audit 2026-12-11

The Kotlin, JNI and Linux C++ code was read line by line: see [android_native_audit.md](android_native_audit.md) (PAI-FE-006) and [client_security_review.md](client_security_review.md) (PAI-FE-007). Key results: `result.success` is called from the IO thread through `Dispatchers.Main.run`; a use-after-free race between `destroy` and an in-flight `nativeInvoke`; no signature on plugin artifacts (SHA-256 from the same backend); the self-update installer and the Dart Ed25519 verifier are sound. `test/updates` passed in the full run. Native code is still not built or run.

## 6. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited document | Audit pass |
| 2026-12-11 | 1.1 | Deep audit section | Deep audit |
| 2026-12-23 | 1.2 | Per-account plugin storage: the device id (`device_id@<account>`), installed plugins (`<app support>/account_plugins/<account>/`, `PluginInstaller.accountId`), plugin settings (`plugin_config@<account>.<plugin>`) and, on Android, a Kotlin plugin's files and cache (`DefaultPluginContext`, account id sent with every `loadNativeModule`) belong to the signed-in account; sign-out unloads every plugin of the session (`PluginService.unloadAllForSignOut`). Upgrade: the shared folder, settings and id of an older version go to the account the backend confirms owns that device id (`DeviceRegistration.adoptedSharedDevice`), never to another | After an account switch the app showed (and reported as installed) the previous account's plugins, and the previous account came back to a new device without its plugins (ISS-0416) |
