# Plugin Architecture

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-001 |
| Title | Plugin architecture: manifest, registry, artifact, device |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Implemented (core); `PluginManager` user-state helpers have defects, see section 5 |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [manifest_and_schema.md](manifest_and_schema.md), [capability_discovery.md](capability_discovery.md), [plugin_lifecycle.md](plugin_lifecycle.md), [plugin_catalogue.md](plugin_catalogue.md), [capability routing (01)](../01_orchestration/capability_routing.md) |
| Related ADRs | None yet. The "backend never imports a plugin artifact" rule is a candidate ADR (see README gaps). |
| Implementation references | `src/pai/plugins/manager.py` (`PluginManager`), `registry.py` (`PluginRegistry`), `manifest.py` / `manifest_models.py` / `manifest_info.py` (`PluginManifest`, `PluginInfo`), `packager.py` (`PluginPackager`), `store.py` (`PluginArtifactStore`), `plugin_registry/` (on-disk registry + plugin interface), `src/pai/api/routes/plugins.py` |

## 2. Problem

A device can do many things (files, shell, camera, screen, input). The backend must know what each one offers, which of the
user's devices have it, what risk each action carries, and must hand the right build to the right device, without ever
running third-party code inside the backend.

## 3. Current implementation

### 3.1 The pieces

| Piece | What it is | Where |
|---|---|---|
| Manifest | One JSON file per plugin version AND platform: identity, runtime, targets, permissions, capabilities (with risk, confirmation, parameters, output shape), optional `configSchema` | `plugin_registry/plugins/<folder>/<version>/<platform>/manifest.json`; model `PluginManifest` |
| Artifact | The build output for that platform: `.so` (native, Linux), `.dex` (Kotlin, Android) or `.py` (Python, server device). Only the files in `<version>/<platform>/artifact/` are ever shipped | `PluginPackager._collect_artifacts` |
| Package | A deterministic `package.tar.gz` of the artifact folder (+ `package.json` sidecar with sha256, size, source digest) | `PluginPackager.package` |
| Registry | In-memory index of EVERY version found on disk; the "newest" view points at the newest version this runtime can host | `PluginRegistry` |
| Manager | `Manager` subclass the rest of the backend talks to: catalog, per-user enable, per-device state, config, permission reports, operations | `PluginManager` |
| Catalog entry | `PluginInfo`: a display-only projection of a manifest (no schemas) plus `packageUrl`, `checksum`, `size`, `builtin`, `compatible` | `manifest_info.py` |
| Interface contract | The 5-operation plugin interface (`attach`, `describe`, `invoke`, `request_permissions`, `shutdown`) implemented in Python, C ABI and Kotlin | `plugin_registry/interface/CONTRACT.md`, `interface/python/plugin.py`, `interface/c/pai_plugin_abi.h`, `interface/kotlin/` |
| Device side | `pai-device` downloads, verifies, installs and runs the artifact; separate package, imports nothing from `pai` | `device/src/pai_device/plugins.py` (not audited here; module 03) |

### 3.2 Two axes: where it runs vs what it is written in

`runtime.kind` (`server` | `device`) says where it runs; `type` (`native|kotlin|swift|python|javascript`) says what it is written in.
The manifest model enforces `runtime.kind = server` iff `deviceTypes` contains `server` (`PluginManifest._finalize`). At
routing time a plugin with a downloadable artifact always runs on a DEVICE through `DeviceExecutor`; `kind: server` means a
server-type device (`pai-device`, `deviceTypes: [server]`), not the backend process. Only built-in plugins (`builtin=True`:
`agent`, `web_search`, `notes`, `maps`, `documents`) are served by the backend itself; they are registered with
`PluginManager.register_builtin_plugin` and have no artifact. This matches CLAUDE.md and `CapabilityRouter._executor_for`
(see [capability_routing.md](../01_orchestration/capability_routing.md)).

### 3.3 Registry layout and ingestion

- On disk: `<registry>/<folder>/<X.Y.Z>/<platform>/manifest.json` and `.../<platform>/artifact/<files>`. The manifest `id` is the folder name or `<folder>_<platform>` (e.g. folder `files` holds ids `files` for Linux and `files_android` for Android; folder `computer_control` holds `computer_control_linux` and `computer_control_android`; `camera` holds `camera_linux`; `browser` holds `browser_linux`).
- `PluginRegistry.discover` walks every folder/version/platform, loads each manifest through `load_manifest_file` (JSON Schema + Pydantic), packages it and registers `_versions[id][version]`. A bad version is logged and skipped; it does not hide other versions of the same plugin (`test_registry_skips_version_without_artifact_folder_but_keeps_others`).
- `_rebuild_latest` points the flat maps (`_info`, `_manifests`, `_paths`, `_capability_registry`) at the newest version whose `schemaVersion`, `minPaiVersion` and (for catalog queries) `minAppVersion` this runtime accepts. If none is compatible the newest is still listed so the UI can explain why, but its capabilities are not advertised.
- Older versions stay addressable (`get_manifest(id, version)`) because a device may still have them installed; what a device can do is decided by the version it actually has.
- One platform per `(id, version)`: `_register` raises "Duplicate plugin" if two platform folders produce the same id and version, so a plugin that wants two platforms under ONE id would silently lose the second. The shipped plugins avoid this with distinct ids per platform.

### 3.4 Artifact store

`create_artifact_store(PluginConfig)` returns `LocalArtifactStore` (default; URL = `/api/v1/plugins/artifacts/<id>/<ver>/<platform>/package.tar.gz`, resolved and checked to stay under `packages_root`), `FileArtifactStore` (`file://`) or `S3ArtifactStore` (uploads on every `url_for` call, presigned URL). The `GET /plugins/artifacts/{path}` route only works with `LocalArtifactStore` (HTTP 500 otherwise). The tarball is deterministic (mtime 0, uid/gid 0, mode `0o755` for every file, fixed gzip header), so the same sources always give the same checksum; the cache is revalidated against a source digest and the tarball hash.

### 3.5 Safety properties

- A manifest is declarative: it never contains code; it is rejected before anything is downloaded (JSON Schema, then Pydantic).
- Capability risk, confirmation and preconditions come from the manifest, never from the LLM (`CapabilitySpec`; `requires_confirmation` in `TaskSpec` is read from here, per CLAUDE.md).
- The packager refuses symlinks, `..`, absolute paths and a declared artifact that is not inside the artifact folder; dotfiles never ship.
- Sensitive parameters/results declared in manifests are registered with the observability layer at startup (`PluginManager._on_initialize`: `sensitive_rules.load_manifest`, `file_params.load_manifest`), so traces hide them from the first request.

### 3.6 Dead or stale code in the package

- `src/pai/plugins/base.py` (`BasePlugin`, `PluginState`): not imported anywhere in `src/` or `tests/`; the real plugin contract is `plugin_registry/interface/`. Stale.
- `src/pai/plugins/manifest_keys.py` (`K`): not imported anywhere; also wrong (`K.Cap.REQUIRE_CONFIRMATION = "require_Confirmation"` while the field is `requireConfirmation`; `K.Cap.PRECONDITIONS`, `K.Runtime.LANGUAGE` do not exist in the model).
- `PluginRegistry.get_plugins_for_capability`, `get_all_capabilities`, `has_capability`, `has_plugin`, `get_all_manifests`: no caller in `src/` or `tests/`; the router builds its own index (see [capability_discovery.md](capability_discovery.md)).
- `PluginManager._catalog` is never filled, so `get_plugin_for_capability` (no callers) always returns `None`, and `get_status()` always reports `plugin_count: 0`.
- `PluginManager.get_plugin_by_name`, `build_install_request`, `_serialize_plugin`: no callers in `src/`.

## 4. Implementation status

Implemented. Evidence: `tests/plugins/test_packager_artifact_folder.py`, `test_plugin_versions.py`, `test_manifest_schema.py`, `test_manifests_and_device_enums.py` pass. Verified 2026-12-11 by running `.venv/bin/python -m pytest tests/plugins tests/security/test_manifest_permissions_resolve.py -q -p no:cacheprovider`: 408 passed. `.venv/bin/pai-validate-manifests plugin_registry/plugins` accepts all 62 manifests (17 plugin folders). `PluginManager` itself (enable/disable, `list_user_plugins`, `get_status`) has no direct test.

## 5. Known limitations

- Several `PluginManager` methods are defective: see the README gaps table (`list_user_plugins` filter, `get_status`, `/plugins/system/reload`).
- `GET /plugins/system/status` has no admin dependency and reports the registry directory path; the route declares no `get_current_admin` dependency (whether the auth middleware alone gates it was not checked).
- The S3 store uploads inside `url_for`, from `PluginRegistry._register` (once per registered version at every discovery, including each `/plugins/system/reload`), and creates a boto3 client each time.
- The registry loads and packages every version of every plugin at startup (53 MB under `plugin_registry/plugins`, 48 committed binaries; the same binary is committed again for each patch version, e.g. `shell` 1.0.0 to 1.0.2 and `desktop` 1.2.0 to 1.2.2 are byte-identical).
- `plugin_registry/README.md` documents an older layout (`<id>/<version>/manifest.json`, artifact next to the manifest, a `server/` platform folder); the code requires `<platform>/manifest.json` and `<platform>/artifact/`. See [manifest_and_schema.md](manifest_and_schema.md).

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |

**Change 2026-12-22 (low-severity issue pass):** ISS-0035: `plugins/base.py`, `plugins/manifest_keys.py` and the registry accessors `get_plugins_for_capability` / `get_all_capabilities` were deleted (the two notes above about them are now history).
