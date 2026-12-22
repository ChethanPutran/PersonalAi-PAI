# Plugin Catalogue

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-008 |
| Title | The 17 shipped plugin folders (20 manifest ids): targets, capabilities, permissions, dependencies, test coverage |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the shipped registry as of 2026-12-11) |
| Implementation status | Implemented (manifests Verified: all 62 pass `pai-validate-manifests`; plugin behaviour verified only where the Test column says so) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [manifest_and_schema.md](manifest_and_schema.md), [files_plugins.md](files_plugins.md), [shell_plugins.md](shell_plugins.md), [browser_plugin.md](browser_plugin.md), [computer_control_plugin.md](computer_control_plugin.md), [capability_discovery.md](capability_discovery.md) |
| Implementation references | `plugin_registry/plugins/<folder>/<version>/<platform>/manifest.json` and `artifact/`, `plugin_registry/interface/`, `plugin_registry/shared/` (C++ helpers), `src/pai/security/risk/registry.py` (risk of built-ins and bound parameters), `tests/plugins/` |

## 2. Problem

One place to see what ships, where it runs, what it can do and how well each piece is tested, so a change to one plugin can be
judged against the rest.

## 3. Current implementation

### 3.1 Shipped plugins (latest version per manifest id; the number in brackets is how many versions are in the registry)

Source: manifests read 2026-12-11. "Confirm" = capabilities with `requireConfirmation: true` of the total.

| Manifest id | Folder/platform | Latest | Type/kind | Device types | Caps | Confirm | Declared permissions | pip deps |
|---|---|---|---|---|---|---|---|---|
| `browser_linux` | browser/linux | 1.0.6 (6) | python/server | server | 3 | 3 of 3 | none | playwright, httpx; `postInstall: python -m playwright install chromium` |
| `camera_android` | camera/android | 1.0.3 (4) | kotlin/device | phone, tablet | 2 | 2 of 2 | camera, microphone, filesystem | - |
| `camera_linux` | camera/linux | 1.0.6 (4) | native/device | desktop | 3 | 2 of 3 | camera, microphone, filesystem | - |
| `computer_control_android` | computer_control/android | 1.0.2 (3) | kotlin/device | phone, tablet | 11 | 8 of 11 | screen, input | - |
| `computer_control_linux` | computer_control/linux | 1.0.2 (3) | native/device | desktop | 11 | 8 of 11 | screen, input | - |
| `contacts` | contacts/android | 1.0.2 (3) | kotlin/device | phone, tablet | 2 | 2 of 2 | contacts | - |
| `desktop` | desktop/linux | 1.2.3 (6) | native/device | desktop | 13 | 7 of 13 | clipboard, notifications, network | - |
| `device_info` | device_info/android | 1.0.3 (4) | kotlin/device | phone, tablet | 1 | 0 of 1 | none | - |
| `device_info` | device_info/linux | 1.0.3 (4) | native/device | desktop | 1 | 0 of 1 | none | - ([PAI-PLG-018](linux_location_device_info.md)) |
| `docker_server` | docker_server/linux | 1.0.0 (1) | python/server | server | 7 | 5 of 7 | process, server | stdlib only |
| `files` | files/linux | 1.2.3 (8) | native/device | desktop | 14 | 13 of 14 | filesystem | - |
| `files_android` | files/android | 1.2.3 (5) | kotlin/device | phone, tablet | 7 | 6 of 7 | filesystem | - |
| `files_server` | files_server/linux | 1.1.7 (8) | python/server | server | 15 | 14 of 15 | filesystem | stdlib only |
| `git_server` | git_server/linux | 1.0.0 (1) | python/server | server | 5 | 3 of 5 | filesystem | stdlib only |
| `input` | input/linux | 1.0.4 (5) | native/device | desktop | 8 | 6 of 8 | input | - |
| `location` | location/android | 1.0.4 (5) | kotlin/device | phone, tablet | 1 | 1 of 1 | location | - |
| `location` | location/linux | 1.0.4 (5) | native/device | desktop | 1 | 1 of 1 | location | gio; XDG Location portal ([PAI-PLG-018](linux_location_device_info.md)) |
| `phone` | phone/android | 1.0.2 (3) | kotlin/device | phone, tablet | 9 | 4 of 9 | clipboard, notifications | - |
| `screen` | screen/linux | 1.1.4 (5) | native/device | desktop | 1 | 1 of 1 | screen | - |
| `shell` | shell/linux | 1.0.2 (3) | native/device | desktop | 1 | 1 of 1 | shell | - |
| `shell_server` | shell_server/linux | 1.0.0 (1) | python/server | server | 1 | 1 of 1 | shell | stdlib only |
| `system_server` | system_server/linux | 1.0.0 (1) | python/server | server | 8 | 3 of 8 | network, process, server | stdlib only |

62 manifests in total (all versions, all platforms). Native Linux plugins: `.so` loaded through the C ABI; Android: `.dex` through the Kotlin plugin API; server devices: one `.py` file implementing the Python `Plugin` contract. Architectures: x86_64 for Linux, x86_64 + arm64 for Android. The built-in families (`agent`, `web_search`, `notes`, `maps`, `documents`, ...) are not in this registry (module 12).

### 3.2 Capabilities (latest version)

| Plugin | Capabilities | Notable risk/confirmation facts |
|---|---|---|
| `browser_linux` | `browser.navigate`, `browser.fill_form`, `browser.book` | all three ask first; no explicit risk (inferred medium) |
| `camera_*` | `camera.capture`, `camera.record` (+ `camera.stream` on Linux) | Android: capture medium, record high, both ask first. Linux: no explicit risk; `camera.stream` has `requireConfirmation: false` in the manifest, its HIGH risk comes from the backend registry (`security/risk/registry.py`) |
| `computer_control_*` | `computer.status|observe|click|long_press|type|key|scroll|swipe|apps.list|apps.launch|apps.foreground` | `observe` medium, six input actions high, status/apps.list/apps.foreground low; see [computer_control_plugin.md](computer_control_plugin.md) |
| `contacts` | `contacts.search`, `contacts.get` | both medium, ask first |
| `desktop` | `clipboard.read|write`, `audio.play|speak|volume`, `media.control`, `notifications.read|dismiss|send`, `app.launch|open|close|list` | `app.close` is the only explicit risk (high); 7 of 13 ask first |
| `device_info` | `device.info` | no confirmation |
| `docker_server` | `docker.ps|logs|inspect|stats|start|stop|restart` | `docker.ps` and `docker.stats` do not ask; start/stop/restart bound to one container (CLAUDE.md) |
| `files`, `files_server`, `files_android` | `files.list|read|write|stat|delete|copy|move` everywhere; + `grep|mkdir|hash|diff|du|archive|extract` (Linux, server), `read_many` (server) | `files.stat` is the one that does not ask; see [files_plugins.md](files_plugins.md) |
| `git_server` | `git.status|log|diff|show|branch` | read-only; 3 of 5 ask first |
| `input` | `input.start|status|stop`, `keyboard.type|key`, `mouse.move|click|scroll` | six high, `input.status`/`input.stop` low and without permission by design |
| `location` | `location.get` | medium, ask first |
| `phone` | `clipboard.read|write`, `notifications.send`, `audio.volume`, `media.control`, `flashlight.set`, `app.list|launch|open` | 4 of 9 ask first |
| `screen` | `screen.capture` | high |
| `shell`, `shell_server` | `shell.exec` | commandPrefix precondition, asks every time; see [shell_plugins.md](shell_plugins.md) |
| `system_server` | `system.info|cpu|memory|disk`, `process.list|kill`, `network.check`, `service.status` | `process.list`, `process.kill`, `network.check` ask first; `process.kill` bound to one pid (CLAUDE.md) |

Capability ids shared by several plugins (alternative targets of the same capability): `files.*` (3 plugins), `shell.exec` (2), `clipboard.read|write`, `audio.volume`, `media.control`, `notifications.send`, `app.list|launch|open` (`desktop` and `phone`), `computer.*` (2), `camera.capture|record` (2). Each has ONE contract (`plugin_registry/contracts/<family>.json`, PAI-ORCH-034 4.7) that every platform implements or lists as `unsupported`; `plugin_registry/tests/registry/test_registry_shared_contracts.py` holds them to it.

### 3.3 Test coverage

| Plugin | Where tested | Run for this document? |
|---|---|---|
| `files` (native) | `plugin_registry/tests/plugins/files/test_files_native_plugin.py` (7: loads `libpai_files.so` 1.2.1 through the device ctypes adapter; manifest parity, list/read/grep/mkdir/hash/diff/du/archive) | yes, passed |
| `files_server` | `plugin_registry/tests/plugins/files_server` (25), `test_document_index.py` (8) | yes, passed |
| `shell_server` | `plugin_registry/tests/plugins/shell_server` (8) | yes, passed |
| `system_server`, `git_server`, `docker_server` | `plugin_registry/tests/plugins/system_server plugin_registry/tests/plugins/git_server plugin_registry/tests/plugins/docker_server plugin_registry/tests/registry/test_registry_server_ops_shared.py` (14) | yes, passed |
| `browser_linux` | `plugin_registry/tests/plugins/browser_linux/test_browser_navigate_http_errors.py` (5: only the `http_failure` helper); `tests/test.html` fixture in each version folder is a manual page | yes (helper only); `navigate`, `fillForm`, `book` are untested |
| `computer_control_linux` | `plugin_registry/tests/plugins/computer_control_linux` (`test_computer_control_linux_native_behaviour.py` drives the C++ unit binary with ASan/UBSan, ABI/consent tests, mock portal, private X server + AT-SPI end-to-end; the helpers it runs stay in `1.0.6/linux/tests/`; `test_computer_control_linux_output_schemas.py`); the pytest file moved out in 1.0.6 (ISS-0347, ISS-0389) | yes, passed |
| `desktop`, `input` | `plugin_registry/tests/plugins/desktop` and `.../input` (stub programs on PATH / a mock remote-desktop portal; every capability called, results checked against `outputSchema`) ; desktop's old in-tree `tests/test_desktop_1_2_0.py` was ported to `plugin_registry/tests/plugins/desktop/test_desktop_native_behaviour.py` (ISS-0347); input's in-tree `test_input_1_0_0.py` (87 tests) was ported to `plugin_registry/tests/plugins/input/test_input_native_behaviour.py` and input 1.0.4 ships without it (ISS-0389) | yes, passed |
| `screen` | `plugin_registry/tests/plugins/screen` (`test_screen_native_behaviour.py`: the 19 tests of the old in-tree `tests/test_screen_1_1_0.py`, mock portal and stub capture tools; `test_screen_output_schemas.py`); screen 1.1.4 ships without the in-tree file (ISS-0389) | yes, passed |
| `files_android` | `plugin_registry/tests/plugins/files_android` (manifest and Kotlin source: schema keys equal the keys `FileOps` builds; cannot run in CI) plus the Kotlin unit tests | yes, passed |
| `location`, `contacts`, `device_info`, `phone`, `computer_control_android` | Kotlin unit tests under `<version>/android/src/test/kotlin` (e.g. `FilesPluginTest`, `FileOpsTest`, `LocationRulesTest`, `ContactRulesTest`, `InfoRulesTest`, `ControlRulesTest`); none for `camera_android` sources found | no |
| `camera_linux` | `plugin_registry/tests/plugins/camera_linux` (`camera.stream` runs and always fails; capture/record are called only on a machine without a camera) | yes, passed |
| `files` (native, 1.2.3) | also `plugin_registry/tests/plugins/files/test_files_native_output_schemas.py` (all 14 capabilities, success and failure, results checked against `outputSchema`) | yes, passed |
| `shell` (native) | none found in `tests/`, `device/tests` or in-tree; `plugin_registry/tests/test_plugins.sh` references the plugins (script, not run) | no |
| Contract / ABI / packaging | `plugin_registry/tests/test_contract.py`, `test_cabi_conformance.py`, `test_abi_single_source.py` (packaging: `tests/plugins/test_registry_packaging.py`) | no (outside `tests/`) |
| All manifests | `tests/plugins/test_manifest_schema.py` (every manifest passes schema and models), `test_manifests_and_device_enums.py` (artifact exists), `tests/security/test_manifest_permissions_resolve.py` | yes, passed |

## 4. Implementation status

Implemented: every listed manifest validates and packages. Verified only for the rows marked "yes, passed" above (`.venv/bin/python -m pytest tests/plugins tests/security/test_manifest_permissions_resolve.py -q -p no:cacheprovider` -> 408 passed). Native, Kotlin and in-tree suites were not executed.

## 5. Known limitations

- **`browser_linux` parameters** now match its code (snake_case since 1.0.8, the old camelCase names still accepted); 1.0.1 to 1.0.7 keep the mismatch as released history: [browser_plugin.md](browser_plugin.md).
- **`browser_linux` declares no permission** at either level, yet it opens arbitrary URLs with a persistent login store and can submit forms and "book"; it relies on `requireConfirmation` only. No `network` permission, no URL scheme or private-address filter (contrast `web_search`'s SSRF guard in the built-in readers).
- **No plan-time precondition check exists on the backend** for `commandPrefix` or `pathInRoots` ([shell_plugins.md](shell_plugins.md)).
- `shell` (native) has no automated test in the repository and a wider default whitelist than the server variant (it includes `cp`, `mv`, `mkdir`, `top`, `htop`, `xdg-open` and image viewers).
- `camera_linux` and `shell` native plugins: no test found; `camera_android` Kotlin sources: no test found.
- Committed binaries are duplicated per patch version (see [plugin_versioning_and_release.md](plugin_versioning_and_release.md)).
- Capability ids shared between plugins have different parameter schemas per platform in places (for example `files.list` on Android vs server); the router declares no output shape when shapes differ (module 01).
- `x-pai-kind: file` (manifest marker for file-typed parameters) is used by no shipped manifest; file parameters come from the hard-coded `FILE_PARAMETERS` in `src/pai/planning/artifacts.py`.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial catalogue from source audit | Design docs system |
| 2026-12-15 | 1.1 | `input` 1.0.4 and `screen` 1.1.4 (no test file in the version folder; libraries unchanged); the in-folder tests of `input`, `screen` and `computer_control_linux` now run from `plugin_registry/tests/plugins/` | ISS-0389 |

**Change 2026-12-22 (low-severity issue pass):** ISS-0045: tests added for `release.py` and `PluginManager.enable/disable` (`tests/plugins/test_release_and_enable.py`).
