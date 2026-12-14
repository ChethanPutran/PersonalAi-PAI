# Native plugin C ABI v2 (typed JSON in and out, binary blobs on the side)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-016 |
| Title | Native plugin C ABI v2: one JSON object in, one JSON object out, plus binary blobs; v1 dropped |
| Module | [02 Plugin system](README.md) |
| Status | Approved (owner decision 2026-12-14) |
| Owner | Chethan |
| Created | 2026-12-14 |
| Last Updated | 2026-12-14 |
| Version | 1.1 |
| Related Documents | [PAI-PLG-004](manifest_and_schema.md), [PAI-PLG-005](plugin_versioning_and_release.md), [PAI-PLG-007](device_plugin_state.md), [PAI-PLG-012](computer_control_plugin.md), [transfer service](../03_device_management/README.md) |
| Related ADRs | none |
| Implementation References | `plugin_registry/interface/c/pai_plugin_abi.h`, `plugin_registry/shared/pai_plugin_common.h`, `plugin_registry/shared/third_party/nlohmann/`, `plugin_registry/interface/CONTRACT.md`, `plugin_registry/interface/vectors.json`, `device/src/pai_device/plugins.py`, `device/src/pai_device/blobs.py`, `frontend/linux/runner/agent/plugins/`, `frontend/android/app/src/main/cpp/native_loader.cpp`, `src/pai/plugins/manifest_models.py` |

## 2. Problem Statement

ABI v1 (`pai_kv_t`, `pai_kv_list_t`) carried only string key/value pairs. Every number, boolean and list therefore travelled
as text: the app turned only `ok` into a boolean, everything else reached the backend as a string, and ten `outputSchema`s had to
declare `"type": "string"` for a count or a flag (ISS-0304 finding 1, `native_kit.coerce_to_schema`). A plugin could not return
nested data or take a structured parameter, and there was no way to return an image except by writing a file. The Python
(`PythonPluginAdapter`) and Kotlin adapters already speak typed JSON; only native C/C++ did not. The device agent's
`NativePluginAdapter` expected yet another, never implemented, symbol set (`pai_plugin_init`/`pai_plugin_invoke`), so no native
plugin could run under `pai-device` at all.

## 3. Goals and Non-Goals

### Goals
- Native plugins get the same typed JSON contract as Python and Kotlin plugins (real numbers, booleans, null, arrays, objects).
- Binary data (screenshots, photos) travels beside the JSON, never inside it.
- ONE ABI: v1 is removed, with no compatibility shim and no dual loading. A library that does not speak v2 is refused with `abi_unsupported`.
- The C++ runtime keeps its uniformity guarantees (`ok`, snake_case `error`, `message`, exceptions become `device_error`).

### Non-Goals
- No streaming results (a result is one object plus its blobs).
- No new capabilities and no permission changes: ported plugins keep their behaviour.
- Windows and macOS hosts: the ABI is portable, no host exists for them today.

## 4. Current Implementation (before this change)

| Piece | v1 behaviour |
|---|---|
| Header | `pai_plugin_module_t` with `invoke(cap, const pai_kv_list_t*, pai_kv_list_t* out, char** err)` |
| Runtime | `ResultMap = std::map<string,string>`, `ok` = `"true"`/`"false"` |
| Linux app runner | `DynamicLoader` -> `PluginModule::Invoke(map<string,string>)`, `plugin_channel.cc` stringified every Flutter value |
| Android | `native_loader.cpp` JNI, string maps |
| `pai-device` | `NativePluginAdapter` for a symbol set no plugin exports |

## 5. Design

### 5.1 The C ABI (`interface/c/pai_plugin_abi.h`, `PAI_PLUGIN_ABI_VERSION 2`)

```c
int invoke(const char* capability, const char* params_json, pai_result_t* out);   // 0 = ok:true, 1 = failure; out filled in BOTH cases
typedef struct { char* json; pai_blob_t* blobs; size_t blob_count; } pai_result_t;
typedef struct { const char* name; const char* mime_type; const unsigned char* data; size_t length; } pai_blob_t;
void free_result(pai_result_t*);      // the plugin frees everything it returned; the host calls it once per invoke
int  pai_plugin_abi_version(void);    // exported; the host reads it BEFORE pai_plugin_module_create
```

- `params_json` is one JSON object (`{}` when there is nothing). The result `json` is one object following the unchanged result
  contract: `{"ok": true, ...}` or `{"ok": false, "error": "snake_case_code", "message": "...", "hint": "..."}`.
- `request_permissions(const char** permissions, size_t count, pai_result_t* out)` fills the same struct.
- `invoke` may be called concurrently unless the manifest says otherwise (unchanged).
- `name()`, `capabilities()`, `permissions()` are unchanged.
- **Version check.** A host looks up `pai_plugin_abi_version` first. A library without it (every v1 library) or with another
  value is refused with the error code `abi_unsupported` ("This plugin was built for an older plugin interface; install a newer version of it") and
  is never given a module call. After `create` the host also compares `module->abi_version`.
- The `{ok, error, message}` rules and the shared codes are unchanged. New shared codes: `abi_unsupported` (host), `blob_too_large`,
  `result_too_large` (runtime and host).

### 5.2 Blobs

- A plugin attaches a blob with the runtime call `AttachBlob(name, mime_type, bytes)` which returns the JSON reference
  `{"$blob": "<name>"}`; the plugin puts that object where the data belongs: `{"ok": true, "image": {"$blob": "frame"}, "width": 640}`.
  Chosen over a plain `"blob": "frame"` field because the reference marks the place in the schema where the data goes, can sit at
  any depth (a list of frames), and a string that happens to equal a blob name is never mistaken for one.
- `name` is `[a-z0-9_]{1,32}`, unique within the result. Every `{"$blob": n}` must name an attached blob (a dangling reference is a plugin bug and becomes `device_error`); a failure result carries no blobs.
- **Caps** (header constants, enforced by the runtime AND by every host): 4 blobs per result, 8 MiB per blob, 16 MiB of blob data per
  result, 4 MiB of result JSON. Over a cap: `blob_too_large` / `result_too_large` (the data is refused, never cut).
- **Delivery to the backend.** The host copies the bytes out, calls `free_result`, and stores each blob as a file in the device's
  PAI blob folder (`<state_dir>/blobs` for `pai-device`, the app's data folder `blobs` for the Linux app, the app cache `blobs` folder on
  Android), mode 0600, file name `blob_<16 hex>.<extension from the mime type>`. It replaces every `{"$blob": n}` in the result by a descriptor
  `{"blob": n, "mime_type": "image/png", "size": 1234, "sha256": "<hex>", "path": "<absolute path on this device>"}`. The result
  frame on the wire stays small JSON: **no base64 on the wire**, so a picture can never end up in a model prompt by accident
  (`pai.agent.computer.format_observation` drops screenshots for that reason). This is the same mechanism screenshots and photos use today
  (the plugin result carries a path on the device, "pass it on as a file"); the backend moves the bytes with the existing transfer
  service (`transfer.send` with `path`, source = that device), whose `TransferPolicy` is told to accept the blob folder as a send root
  (the same exception the phone cache folder has). The blob folder is bounded: files older than 24 h are removed whenever a blob is
  written and at agent start, and the folder is trimmed to 256 MiB (oldest first).
- `outputPath`-style file results (`camera.capture`, `screen.capture`) stay: the user's folder rules scope those, and the plugin keeps
  writing them. Blobs are for results that have no file of their own (see section 7.3 for which capabilities use them).

### 5.3 The C++ runtime (`shared/pai_plugin_common.h`)

- One dispatch function: `Json Dispatch(const std::string& capability, const Json& params, std::string& error)`, `Json = nlohmann::json`.
- Vendored **nlohmann/json 3.11.3** (single header, MIT licence, `shared/third_party/nlohmann/json.hpp` + `LICENSE.MIT`). Chosen over a
  hand-written value class: complete, well tested parser and number handling (int64, double, unicode), small API the plugin
  authors already know; cost is compile time (about 5 s per translation unit) and about 0.5 MB of source.
- Typed helpers: `Has`, `Str`, `Int`, `Num`, `Bool`, `StrList` (missing/null = the default, wrong type = `BadParameter` = `bad_parameter`),
  `AttachBlob`.
- The runtime still makes every result uniform in one place (`ok` boolean, `error` code via `ToCode`, `message`, extras kept), turns exceptions into
  `device_error` and a JSON type error into `bad_parameter`, replaces invalid UTF-8 in results (shell output, file names) instead of failing,
  enforces the caps and the blob-reference rule, and answers a non-object or non-JSON `params_json` with `bad_parameter`.

### 5.4 Manifest

`platforms.<platform>.abiVersion` (integer, only `2` is valid) names the ABI of the library. It is required of a `type: native`
manifest from `schemaVersion` 3 on. This is a manifest STRUCTURE change: `manifest_schema_max` is raised from 2 to 3 in `pyproject.toml`,
`pai-sync-versions --write` refreshed the device agent, app and backend copies and `manifest_structure.lock.json`. Every ported plugin
version declares `"schemaVersion": 3`, so an older server (max 2) refuses it up front instead of failing on the unknown field.
Changed together: `manifest_models.py` (`PlatformSpec.abiVersion: Literal[2] | None`), `manifest.py` (native needs it from v3), `manifest.schema.json`,
`manifest_keys.py`, the Dart `PlatformSpec`. A native plugin version without `abiVersion` is a v1 library; it stays in the registry as history
(released folders are immutable) but every host refuses to load it (`abi_unsupported`) and the registry test requires the NEWEST version of every native plugin to be v2.

### 5.5 Hosts

| Host | Change |
|---|---|
| `pai-device` `NativePluginAdapter` | rewritten for the module table: ctypes mirror of the header, version symbol check, JSON in/out, blobs to `BlobStore`, `abi_unsupported`, the caps, one call at a time |
| Linux app runner (`dynamic_loader.cc`, `plugin_module.h`, `plugin_manager.cc`, `plugin_channel.cc`) | `PluginModule::Invoke(json) -> json + blobs`; Flutter values converted to JSON with their types; results back as typed Flutter values |
| Android JNI (`native_loader.cpp`) and Kotlin side | same: typed values through `JSONObject`/`org.json` |
| `plugin_registry/tools/pai_test.py`, `native_kit.py` | ctypes mirror of v2, typed results |

## 6. Design Alternatives

| Alternative | Why not |
|---|---|
| Keep v1 and add v2 beside it (dual loading) | Owner decision: one ABI. Two loaders means two sets of bugs on three hosts. |
| Embed blobs as base64 in the JSON | Inflates 33 %, doubles memory, puts megabytes in result frames and traces, and invites the model to read them. |
| Return a file path for every image (v1 style) | Forces a folder decision into each plugin; the folder rules belong to the device. Kept where the user chooses the path (`outputPath`). |
| Own small JSON value class | Another parser to maintain and to get wrong (numbers, escapes); the library is vendored once. |
| `"blob": "frame"` plain field | Cannot say where in the result the data belongs; collides with a text value. |

## 7. Implementation Plan

1. Header, runtime, vendored JSON, vectors, conformance, CONTRACT.md (this document's phase 1).
2. Hosts: `pai-device`, Linux runner, Android JNI.
3. Port every native C++ plugin to a new patch version: `camera`, `computer_control`, `desktop`, `files`, `input`, `screen`, `shell`.
4. Tests: every capability named, results validated against typed `outputSchema`s, no `coerce_to_schema`.

### 7.3 Ported plugins (new version each; behaviour kept)

See the changelog of each manifest. `camera` also rejects a `camera.record` duration outside 1000..60000 ms before the device is opened,
rejects an empty `outputPath` or one without a file name, and drops `camera.stream` (it always answered `stream_not_implemented`);
`desktop` answers every failure with a `message` (ISS-0304 finding 4).

## 8. Implementation Status

| Phase | State |
|---|---|
| 1 header, shared runtime, vendored JSON, conformance vectors, CONTRACT.md | Done 2026-12-14 |
| 2 hosts: `pai-device` `NativePluginAdapter`, Linux runner (`frontend/linux/runner/agent/plugins/`), Android JNI + Kotlin | Done 2026-12-14. The `pai-device`, Linux loader and JNI C++ parts are built and tested here; the Android Kotlin / Gradle / NDK parts and the Dart model change are written but NOT built or run (no SDK, NDK or Flutter run in this environment) |
| 3 ports: `camera` 1.0.8, `computer_control` (linux) 1.0.4, `desktop` 1.2.4, `files` 1.2.5, `input` 1.0.2, `screen` 1.1.3, `shell` 1.0.3 | Done 2026-12-14; libraries rebuilt on a glibc 2.35 host (they need at most glibc 2.34; the 1.0.x libraries needed 2.38) |
| 4 tests | Done 2026-12-14: every capability of every ported plugin is named in `plugin_registry/tests/plugins/<plugin id>/`, results are validated against the typed `outputSchema` (no `coerce_to_schema`), `registry/test_registry_native_abi.py` pins `abiVersion` 2, the exported version symbol and the blob limits |

### 8.1 Behaviour changes made while porting

- `camera.stream` is implemented: a bounded preview (`frames` 1..4, `interval_ms` 100..2000) of JPEG frames from one open of the camera, each frame a blob. It still asks first (`requireConfirmation`, HIGH in the risk registry). The success path needs a camera and was NOT run (this machine has none): the refusals before opening the device and the failure without a device are tested, the success shape is checked against the source and a typed sample.
- `camera.record`: `durationMs` outside 1000..60000 and an empty/folder `outputPath` are refused before the device opens; `device` only accepts `/dev/videoN`. Which folders `outputPath` may write stays the backend's and device agent's folder rules.
- `files.read` with `binary=true` returns the bytes as a blob (`encoding: "blob"`, key `blob`, at most 8 MiB, else `file_too_large`) instead of base64 in `content`.
- `computer.observe` returns the screenshot as `screenshot.image` (blob descriptor) plus `width`/`height`; `app`, `tree` and `screenshot` are left out when not available (the manifest schema allows one type per field, so there is no `null`).
- `desktop`: every failure carries `message` (the runtime adds `Humanize(code)`), so `NO_MESSAGE` in `test_desktop_output_schemas.py` is gone (ISS-0304 finding 4).
- `shell`: `timeoutSec` (the manifest's name) is honoured; 1.0.2 read only `timeout_sec`.
- Manifest gaps closed in the same versions: `files` asks-first capabilities carry `confirmationReason`; path parameters declare `filesystem` (`screen.capture`, `desktop` `audio.play`).

## 9. Testing and Validation

`plugin_registry/tests/test_cabi_conformance.py` runs every vector of `interface/vectors.json` (typed values, null, nested, int64, blobs, caps,
dangling references, invalid UTF-8) against the C++ runtime through the real C ABI. `plugin_registry/tests/test_contract.py` runs the
non-native vectors against the Python reference. Host tests: `device/tests/test_native_adapter.py`, `device/tests/test_blob_store.py`.
Plugin tests: `plugin_registry/tests/plugins/<plugin id>/`.

## 10. Known Limitations and Future Work

- Android: `native_loader.cpp`, the Kotlin classes (`NativeResults.kt`, `CAbiPluginModule.kt`, `DynamicLoader.kt`, `PluginChannel.kt`) and `NativeResultsTest.kt` are not compiled or run here. The JNI C++ is exercised on a desktop JVM with a stub `android/log.h` (`tests/test_android_jni_loader.py`). The Dart `PlatformSpec.abiVersion` field was added and `flutter test` was not run.
- No backend or app code yet moves a blob automatically: the result carries the descriptor and path; the bytes move with the existing transfer service (`transfer.send`), and `transfer_refusal` lets the owner's device read its own stored `blob_*` files.
- Blob files live in a bounded folder (24 h, 256 MiB, oldest first); a result that must outlive that has to be copied by the caller.
- `camera.stream` is a burst, not an open stream (one result per call).
- Windows/macOS have no host; the ABI is portable.
- Android Kotlin plugins and Python plugins already used typed JSON and are unchanged.

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-14 | 1.0 | ABI v2 designed; phase 1 built |
| 2026-12-14 | 1.1 | Hosts (phase 2), plugin ports (phase 3) and tests (phase 4) done; `camera.stream` implemented; ISS-0308 |

## 12. References

[CONTRACT.md](../../plugin_registry/interface/CONTRACT.md), [pai_plugin_abi.h](../../plugin_registry/interface/c/pai_plugin_abi.h),
nlohmann/json 3.11.3 (MIT), [PAI-PLG-004](manifest_and_schema.md), [PAI-PLG-005](plugin_versioning_and_release.md).
