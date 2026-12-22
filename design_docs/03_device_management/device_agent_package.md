# Device Agent Package (`pai-device`)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-006 |
| Title | The separate `pai-device` package: layout, isolation rule, runtime |
| Module | [03 Device management](README.md) |
| Status | Approved (as built); the `sandbox/` folder is not part of the design in practice |
| Implementation status | Implemented (isolation rule Verified by grep; `sandbox/` unused and incompatible with the plugin contract, Verified; id validation and upgrade rollback missing, Verified by running) |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [device_architecture.md](device_architecture.md), [remote_execution.md](remote_execution.md), [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md), [device_updates.md](device_updates.md), [crash_reports.md](crash_reports.md) |
| Related ADRs | none yet |
| Implementation References | `device/pyproject.toml`, `device/src/pai_device/` (`agent/agent.py` `DeviceAgent`, `transport.py` `APIClient`/`WSClient`, `plugins.py`, `config.py`, `config_file.py`, `cli.py`, `_entry.py`, `single_instance.py`, `terminal.py`, `watch/`, `channels/`, `transfer/`, `indexer/`, `crash.py`, `updater.py`), `device/src/pai_update/`, `src/pai/agent_runtime.py` |

## 2. Problem Statement

The code that runs on a user's laptop, server or container must be installable alone, small, and unable to depend on backend
internals (FastAPI, SQLAlchemy, LLM SDKs). It should speak only the backend's public API.

## 3. Goals and Non-Goals

### Goals
- `pip install ./device` yields a working agent; no import of the `pai` package.
- Fail closed on owner switches until the backend says otherwise.
- Survive an unreachable backend (retry, backoff) and bad plugins.

### Non-Goals
- Plugin ABI and manifest format (plugin system module). Terminal, watch, transfer and channel protocols (their own documents).
- The Android/Flutter agent (frontend module).

## 4. Current Implementation

### 4.1 Packaging

`device/pyproject.toml`: name `pai-device`, version `1.0.1.dev1`, Python >= 3.12, dependencies httpx, websockets, pydantic, pyyaml, packaging, argcomplete, cryptography (comment: no backend dependencies). Extras `voice`, `documents`, `dev`. The wheel ships TWO top-level packages: `pai_device` (agent) and `pai_update` (shared update engine, also imported by the backend and the Docker sidecar). Scripts: `pai-server` (`pai_device._entry:main`, runs the agent), `pai-device` (`pai_device.cli:entry`, the CLI), `pai-update-launcher`, `pai-updater`, `pai-desktop-update`, `pai-update-tool`. The root project depends on `pai-device` as a uv workspace member.

### 4.2 The isolation rule

Verified 2026-12-11: `grep -rnE "(from|import)\s+pai(\s|\.|$)" device/src device/tests` returns nothing, and a wider grep for `from pai.` / `import pai` outside `pai_device`/`pai_update` also returns nothing. The reverse direction is intentional and exists: `src/pai/agent_runtime.py` imports `pai_device.agent.agent.DeviceAgent` and `pai_device.config.DeviceConfig` lazily for the embedded agent (`PAI_EMBED_AGENT`), and `src/pai/updates/service.py` and `config/models/update.py` import `pai_update`. The API prefix is re-declared in `transport.py` (`API_PREFIX = "/api/v1"`) rather than imported. No test enforces the rule (gap).

### 4.3 Runtime structure (`DeviceAgent.run`)

1. `APIClient.login()` (password mode or device-credential mode, see [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md)).
2. `DevicePluginManager.load_existing()` starts plugins found under `plugin_dir`.
3. `_register()` ([device_registration.md](device_registration.md)).
4. Signal handlers (SIGINT/SIGTERM) set `_stop`.
5. Background tasks: crash-report upload, `_ws_loop` (reconnect with exponential backoff from `reconnect_min` to `reconnect_max`; close 4401 triggers re-login; 4003 stops the agent; 4500 backs off), `_heartbeat_loop` (WS frame when connected, HTTP otherwise), `_sync_loop` (every `reconcile_interval`, default 60 s, under `_plugin_lock`: reconcile installed vs the backend's `device_plugins`), `_index_loop` (document indexing), `DeviceUpdater`.
6. `_plugin_lock` serializes install, uninstall and sync so the sync loop cannot uninstall a plugin that is mid-install.

Install flow (`_install_plugin`): fetch manifest and index, choose the artifact (own platform, then `python` for server devices only, then others), download, check sha256 against the backend's index, hand to `DevicePluginManager.install` (unpack, dependencies and `postInstall` for Python plugins, start). Progress goes out as `plugin.progress` frames with a keepalive so the backend watchdog does not fail a long dependency install.

Process control: `single_instance.InstanceLock` per state dir (exit code 4 if running); `_entry.main` returns 3 for unwritable storage, 2 for config errors, 75 to ask `pai-update-launcher` for a restart; `--reload` is a dev watcher that needs `watchfiles` (not a declared dependency).

Plugins run IN the agent process: `PythonPluginAdapter` imports the artifact and `NativePluginAdapter` loads a shared library with `ctypes`; calls are serialized per adapter. The agent is not a sandbox for plugins.

### 4.4 `sandbox/` is dead code

`device/src/pai_device/sandbox/` has `sandbox_host.py` (`SubprocessSandbox`: rlimits, empty cwd `/tmp/pai-sandbox`, minimal env) and `sandbox_child.py`. Nothing imports them (grep over the repo), the folder has no `__init__.py`, `-m sandbox_child` would not resolve, and `cwd=/tmp/pai-sandbox` is never created. CLAUDE.md lists "sandbox" among the agent's parts; in effect there is none.

### 4.5 Configuration

Order: environment, YAML file, defaults. File search: `--config`, `$PAI_DEVICE_CONFIG`, `./pai-device.local.yaml`, `./pai-device.yaml`, `~/.pai/pai-device.yaml`. Key env vars: `PAI_BACKEND_URL`, `PAI_EMAIL` or `PAI_SERVER_EMAIL`, `PAI_PASSWORD` or `PAI_SERVER_PASSWORD`, `PAI_ENROLL_TOKEN`, `PAI_HOME`, `PAI_STATE_DIR`, `PAI_PLUGIN_DIR`, `PAI_LOG_DIR`, `PAI_LOG_LEVEL`, `PAI_DEVICE_NAME`, `PAI_DEVICE_TYPE`, `PAI_REMOTE_INSTALL`, `PAI_REMOTE_INVOKE`. State under `$PAI_HOME` (default `~/.pai`): `state/device_id`, `state/device_token`, `state/plugin_config/`, `state/crash/`, `state/updates/`, `plugins/`, `logs/agent.log` + `http.log` (rotating 10 MB x5).

## 5. Known Limitations

- `sandbox/` unused (above). Plugin code has the agent user's full rights; the per-plugin `PathPolicy` and the artifact checksum are the only controls.
- The artifact checksum is compared only when the backend index supplies one (`if expected_sha and actual != expected_sha`, `agent.py` 1304): a missing checksum installs unverified (needs verification whether any published plugin lacks one). The checksum comes from the same backend as the artifact, so it proves integrity, not authenticity (release signing in `pai_update` covers app/agent/backend releases, not individual plugin artifacts).
- `_install_plugin` uses `print()` for developer output (including the full version-info dict with download URLs) next to the logger.
- `device/README.md` is stale: it says `cd server`, `uv sync`, "server" module names, Python 3.10+ (package needs 3.12+), and env names `PAI_EMAIL/PAI_PASSWORD` differ from the `PAI_SERVER_*` names it prints in errors (both are accepted by `config.py`).
- No test enforces the "imports nothing from `pai`" rule.

## 6. Implementation Tasks / Acceptance (for follow-up)

- Add a test that walks `device/src` AST and fails on `import pai` / `from pai`.
- Delete `sandbox/` or wire it (decision needed, record in an ADR if wired).
- Refresh `device/README.md`.
- Refuse install when no checksum is available (or log it loudly).

## 7. Implementation Status and Verification

Implemented. `.venv/bin/python -m pytest device/tests -q -p no:cacheprovider`: 489 passed, 1 skipped (conditional skip in `test_config_file.py`), 2026-12-11. Covered: CLI, config file, credential sign-in, remote access, crash reports, files plugin ids, indexer, path policy, plugin config/packages/post-install and serialization, single instance, storage paths, terminal, transfer, watch, update.

## Deep audit 2026-12-11

Evidence and repros in [device_agent_deep_audit.md](device_agent_deep_audit.md) (PAI-DEV-010) and [server_plugin_adversarial_tests.md](../02_plugin_system/server_plugin_adversarial_tests.md).

- Checksum (section 5): CONFIRMED by running that a missing or empty `checksum` installs with `sha256: None`; a wrong one is refused. The backend packager always sets one (`src/pai/plugins/packager.py:88`), so the gap is device-side tolerance, not a known backend path. `print()` of `vinfo` is at `agent.py:1239`.
- `plugin_id` and `version` from the install frame are not validated: `install("../../escaped", ...)` wrote outside the plugin root and `uninstall("..")` removed the parent of the plugin root (ran). The manifest `id` is not compared with the frame id.
- A failed upgrade leaves the new version registered and stopped, the old files on disk, and no rollback (ran).
- `sandbox/` (section 4.4): CONFIRMED dead; `sandbox_child.py` also loads `plugin.py` and `Plugin({})`, which is not the plugin contract, so it could not run any shipped plugin. `device/README.md` stale lines confirmed (55, 62).
- Tests: `device/tests` 489 passed, 1 skipped (85.5 s). Gaps listed in PAI-DEV-010 section 5.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

**Change 2026-12-22 (low-severity issue pass):** ISS-0020/0169: `pai_device/sandbox/` deleted (it was never imported). `notify-send` runs with `--` in a worker thread; `transfer_id` is validated (`SAFE_TRANSFER_ID`) before it is used in a part-file name.
