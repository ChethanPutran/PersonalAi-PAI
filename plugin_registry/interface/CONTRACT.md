# Plugin interface contract (v2)

One contract, three adapters. Every plugin, in any language, implements the same five operations and speaks the
same JSON. Only the idiom differs.

| Language | Adapter | Where |
|---|---|---|
| Python (server) | `Plugin` base class | `interface/python/plugin.py` |
| C/C++ (Linux, Android JNI) | `pai_plugin_module_t` function table | `interface/c/pai_plugin_abi.h` |
| Kotlin (Android) | `PluginModule` interface | `interface/kotlin/` (Gradle project `:plugin-api`) |

The **manifest is the source of truth** for what a plugin offers (capability ids, parameter schemas, permissions,
risk, confirmation). The interface only *executes*; it never defines capabilities.

## Operations

| # | Operation | Input | Output | Python | C ABI | Kotlin |
|---|---|---|---|---|---|---|
| 1 | `attach` (optional) | host context | none | `attach(ctx)` | (n/a today) | `attach(context)` |
| 2 | `describe` | none | `{name, capabilities[], permissions[]}` | `describe()` | `name()`, `capabilities()`, `permissions()` | `name`, `capabilities`, `permissions` |
| 3 | `invoke` | capability id + params object | result object | `invoke(cap, params)` | `invoke(cap, params_json, out)` | `suspend invoke(cap, params)` |
| 4 | `request_permissions` (optional) | `permissions[]` | result object | `request_permissions(perms)` | `request_permissions(...)` | `suspend requestPermissions(perms)` |
| 5 | `shutdown` | none | none | `shutdown()` | `pai_plugin_module_destroy` | `destroy()` |

Call order: construct → `attach` → `describe` → any number of `invoke`/`request_permissions` → `shutdown`.
`invoke` may be called concurrently unless the manifest says otherwise.

## Wire format

Params and results are **JSON objects** (string keys; values are JSON: string, number, boolean, null, array, object).
Python and Kotlin pass them as native `dict` / `Map<String, Any?>`. The C ABI (v2, the only version) passes the whole
object as one JSON string in and returns one JSON string out, so an integer is a JSON number, a flag a JSON boolean and a list a
JSON array, exactly as in Python and Kotlin. Binary data is not JSON: see "Binary blobs".

## Binary blobs (C ABI)

A native result may carry zero or more blobs beside its JSON: `pai_blob_t {name, mime_type, data, length}`. The result JSON
places each one with a reference object `{"$blob": "<name>"}` (`{"ok": true, "image": {"$blob": "frame"}}`); the C++ runtime
creates it with `AttachBlob(name, mime_type, bytes)`. Limits (all hosts and the runtime): 4 blobs, 8 MiB each, 16 MiB per result,
4 MiB of JSON; over them the result is refused (`blob_too_large`, `result_too_large`). The host copies the bytes out, then calls the
module's `free_result`. It stores each blob as a file in the device's PAI blob folder and the result the backend sees has
`{"blob": "<name>", "mime_type": "...", "size": N, "sha256": "...", "path": "<path on that device>"}` where the reference was
(no base64 on the wire; the file moves with the transfer service). A failure result carries no blobs. Design: PAI-PLG-016.

## Result and error shape

This is what every shipped plugin (Kotlin, C++, Python) already returns, and what the backend reads
(`pai.tasks.user_errors.explain_error` takes `error` as a string). The contract documents it; it does not change it.

```json
{ "ok": true,  "...capability-specific fields...": "..." }
{ "ok": false, "error": "snake_case_code", "message": "plain sentence", "hint": "optional" }
```

- `error` is a **string** code, stable and machine-readable; `message` is for people; `hint` says what to do next.
  Never put secrets in either.
- Shared codes (use these before inventing one): `unknown_capability`, `permission_denied`, `bad_parameter`,
  `missing_required_param`, `no_context_attached`, `timeout`, `device_error`. Capability-specific codes
  (`spawn_failed`, `file_not_found`, `command_not_whitelisted`, ...) are fine and stay as they are.
- An **unknown capability** is `unknown_capability`, never a crash.
- A plugin never throws across the boundary: an uncaught exception becomes `device_error` in the adapter.
- Parameters are validated by the host against the manifest schema before `invoke`; a plugin still re-checks what it
  relies on (a missing/typed-wrong value is `bad_parameter`).
- C ABI v2: `invoke` returns 0 for `ok: true` and 1 for a failure, and fills `out` in both cases (the failure object
  carries `error` and `message`). Memory returned by the plugin (JSON and blobs) is freed with the plugin's `free_result`,
  once per call. A library that does not export `pai_plugin_abi_version() == 2` is refused with the code `abi_unsupported`.

## How each language meets it

- **C/C++ plugins** use `shared/pai_plugin_common.h` (`PAI_PLUGIN_REGISTER`) and set `error = "code"` or
  `"code: detail"`. The runtime makes every result uniform in ONE place: adds `ok`, a snake_case `error`, and a
  `message` (from the detail, or the code spelled out); keeps any extra fields the plugin returned (`hint`,
  `exit_code`, ...); turns a thrown exception into `device_error` and a wrongly typed parameter into `bad_parameter`.
  Handlers get a typed JSON value (`pai::plugin::Json`, vendored nlohmann/json in `shared/third_party/`) and typed
  accessors (`Str`, `Int`, `Num`, `Bool`, `StrList`). A failure returns rc=1 with the full object in `out`; the hosts (Linux
  runner, Android JNI loader, `pai-device`) pass it through. Do not hand-roll the ABI.
- **Kotlin plugins** return `mapOf("ok" to false, "error" to code, "message" to ...)` through a `failure()` helper
  and catch everything else as `device_error` (rethrowing `CancellationException`).
- **Python plugins** (device agent): `PythonPluginAdapter.invoke` normalizes the result (`ok`, a code and message on
  failure), maps a missing parameter (`KeyError`) to `missing_required_param` and any other exception to
  `device_error`, so a plugin may simply raise.

## Conformance

`interface/vectors.json` holds language-neutral cases against a tiny reference plugin (`contract.*`): request in,
expected result out, with strict types (a `true` is not `1`). Every case runs against the C++ runtime; the cases marked
`"scope": "native"` (blobs, size caps, dangling blob references, invalid UTF-8) exist only in the C ABI and are skipped by the
Python reference run.

| Adapter | Test |
|---|---|
| Python reference | `plugin_registry/tests/test_contract.py` |
| C++ runtime (real C ABI, built with g++) | `plugin_registry/tests/test_cabi_conformance.py` (`tests/cabi/echo_plugin.cpp`) |
| Device agent's Python adapter | `device/tests/test_python_plugin_contract.py` |
| Kotlin | review only (no Kotlin runner yet): every plugin uses `failure()` |

Add a vector when the contract changes, then make each adapter pass it.

## Versioning

`interface_version` is `2` (equal to `PAI_PLUGIN_ABI_VERSION`). A change that old plugins cannot satisfy bumps it
and is a new plugin release for every plugin; additive, optional operations do not. Version 1 (string key/value
lists) is gone: no host loads it (`abi_unsupported`), and every native plugin was re-released on v2 (manifest
`platforms.<p>.abiVersion: 2`, `schemaVersion` 3). The newest version of each native plugin must declare it
(`registry/test_registry_native_abi.py`).

## Roadmap (not done yet)

1. Optional self-check at install: `describe()` must agree with the manifest.

## One definition

`interface/c/pai_plugin_abi.h` is the only definition of the C ABI. The Linux runner and the Android JNI loader add
`plugin_registry/interface/c` to their include path; `shared/pai_plugin_abi.h` is a forwarder for plugins built with
`-I shared`. `tests/test_abi_single_source.py` (CI: `plugin-interface.yml`) fails if another copy appears.
