# Plugin interface contract (v1)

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
| 3 | `invoke` | capability id + params object | result object | `invoke(cap, params)` | `invoke(cap, kv, out_kv, err)` | `suspend invoke(cap, params)` |
| 4 | `request_permissions` (optional) | `permissions[]` | result object | `request_permissions(perms)` | `request_permissions(...)` | `suspend requestPermissions(perms)` |
| 5 | `shutdown` | none | none | `shutdown()` | `pai_plugin_module_destroy` | `destroy()` |

Call order: construct → `attach` → `describe` → any number of `invoke`/`request_permissions` → `shutdown`.
`invoke` may be called concurrently unless the manifest says otherwise.

## Wire format

Params and results are **JSON objects** (string keys; values are JSON: string, number, boolean, null, array, object).
Python and Kotlin pass them as native `dict` / `Map<String, Any?>`. The C ABI v1 carries only string key/value pairs
(`pai_kv_t`), so non-string values travel as their JSON text; v2 will pass the whole object as one JSON string
(see "Roadmap").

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
- C ABI v1: the result is the key/value list, with `"ok"` = `"true"`/`"false"` and `"error"` as above. A non-zero
  return plus `out_error` (a code string) is the same failure and the host maps it to the shape above. Memory
  returned by the plugin is freed with the plugin's `free_kv_list` / `free_string`.

## How each language meets it

- **C/C++ plugins** use `shared/pai_plugin_common.h` (`PAI_PLUGIN_REGISTER`) and set `error = "code"` or
  `"code: detail"`. The runtime makes every result uniform in ONE place: adds `ok`, a snake_case `error`, and a
  `message` (from the detail, or the code spelled out); keeps any extra fields the plugin returned (`hint`,
  `exit_code`, ...); turns a thrown exception into `device_error`. A failure returns rc=1 with the code in `err` AND
  the full map in `out`; both hosts (Linux runner, Android JNI loader) pass the map through. Do not hand-roll the ABI.
- **Kotlin plugins** return `mapOf("ok" to false, "error" to code, "message" to ...)` through a `failure()` helper
  and catch everything else as `device_error` (rethrowing `CancellationException`).
- **Python plugins** (device agent): `PythonPluginAdapter.invoke` normalizes the result (`ok`, a code and message on
  failure), maps a missing parameter (`KeyError`) to `missing_required_param` and any other exception to
  `device_error`, so a plugin may simply raise.

## Conformance

`interface/vectors.json` holds language-neutral cases against a tiny reference plugin (`contract.echo`): request in,
expected result out. A case marked `"typed": true` needs a non-string value, which the C ABI v1 cannot carry, so the
C++ run skips it until ABI v2.

| Adapter | Test |
|---|---|
| Python reference | `plugin_registry/tests/test_contract.py` |
| C++ runtime (real C ABI, built with g++) | `plugin_registry/tests/test_cabi_conformance.py` (`tests/cabi/echo_plugin.cpp`) |
| Device agent's Python adapter | `device/tests/test_python_plugin_contract.py` |
| Kotlin | review only (no Kotlin runner yet): every plugin uses `failure()` |

Add a vector when the contract changes, then make each adapter pass it.

## Versioning

`interface_version` is `1` (equal to `PAI_PLUGIN_ABI_VERSION`). A change that old plugins cannot satisfy bumps it
and is a new plugin release for every plugin; additive, optional operations do not.

## Roadmap (not done yet)

1. C ABI v2: `int invoke(const char* capability, const char* params_json, char** out_result_json)` so native
   plugins get the same typed JSON as Python/Kotlin (no more strings-only values).
2. Optional self-check at install: `describe()` must agree with the manifest.

## One definition

`interface/c/pai_plugin_abi.h` is the only definition of the C ABI. The Linux runner and the Android JNI loader add
`plugin_registry/interface/c` to their include path; `shared/pai_plugin_abi.h` is a forwarder for plugins built with
`-I shared`. `tests/test_abi_single_source.py` (CI: `plugin-interface.yml`) fails if another copy appears.
