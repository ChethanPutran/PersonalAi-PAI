# Plugin Versioning and Release

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-005 |
| Title | Version policy, immutability, release packaging, bump tooling |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Partially Implemented (policy checks verified; `scripts/bump_plugin.py` is broken for the real layout; `pai-package-plugin` has no test) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [manifest_and_schema.md](manifest_and_schema.md), [plugin_architecture.md](plugin_architecture.md), [capability_discovery.md](capability_discovery.md) (compatibility and updates) |
| Implementation references | `src/pai/plugins/versioning.py` (`Policy`, `load_policy`, `sync`, `check_manifests`, `check_released`, `sync_main`, `check_main`), `src/pai/plugins/release.py` (`parse_tag`, `release_notes`, `package_release`, `pai-package-plugin`), `src/pai/version.py` (`RUNTIME_VERSION`, `MANIFEST_SCHEMA_MIN/MAX`, `MIN_SUPPORTED_APP_VERSION`, `check_compatibility`), `src/pai/plugins/updates.py`, `scripts/bump_plugin.py`, `pyproject.toml` (`[tool.pai.versions]`, `[tool.pai.plugins]`), `.github/workflows/{versions,plugin-manifests,release-plugin}.yml` |

## 2. Problem

Devices keep old plugin builds for a long time. The server must (a) know whether a plugin can run on this runtime and on the
device's app, (b) never change a build that devices already hold under the same version, (c) show users what an update changes,
and (d) publish exactly the bytes the server serves.

## 3. Current implementation

### 3.1 One source of truth

`pyproject.toml` `[tool.pai.versions]` (runtime, manifest schema min/max, min supported app, app) and `[tool.pai.plugins]` (`registry`, `manifest_name`, `tag_format = "plugin/{id}/v{version}"`, `immutable_released_versions`, `require_changelog_on_update`, `base_ref = "origin/main"`). `pai-sync-versions [--write]` checks, or rewrites, the nine copies (`src/pai/version.py` x4, `[project].version`, `manifest.schema.json` min and max, `frontend/pubspec.yaml`, `frontend/lib/core/app_version.dart`). Ran 2026-12-11: "versions in sync: runtime 1.0.0, manifest schema 1-2, app 1.0.0 (min app 1.0.0)". Unknown `[tool.pai.plugins]` keys are an error.

### 3.2 `pai-check-plugin-versions`

- `check_manifests` (no git): for each `<registry>/<id>/<X.Y.Z>/<platform>/manifest.json`: folder is `X.Y.Z`; manifest `id` is the folder or `<folder>_<platform>`; manifest `version` equals the folder; `schemaVersion` inside the range; `minPaiVersion`/`minAppVersion` not newer than this repository's runtime/app.
- `check_released` (git, against `base_ref` via `merge-base`): any added/modified/deleted file in a version folder that exists on the base is `released-version-immutable` (untracked files count); a whole released version removed is flagged; a new version must be higher than every existing one; an update to an existing plugin needs `changelog.summary` in every platform manifest. Switchable off in `pyproject.toml`.
- Ran 2026-12-11: `pai-check-plugin-versions --no-git` -> "plugin versions OK: 62 manifest(s)"; with git -> "released versions unchanged vs origin/main".
- Policy in practice: the owner has decided released versions may be edited in place during development (project memory note, 2026-11-27), whereas CLAUDE.md still states immutability as the rule. The check is still active; edits to a released folder on a branch will fail CI until either a version is bumped or the check is relaxed. This is a documented contradiction between CLAUDE.md and the working agreement, not a code defect.

### 3.3 Runtime compatibility and updates

`check_compatibility` (see [capability_discovery.md](capability_discovery.md)) gates catalog, install (HTTP 409 `incompatible_version` with code/reason/required) and routing. The registry keeps every version; `build_update_info` offers only the newest runnable version for a device and reports a newer-but-blocked one with the reason. The `changelog` block (`summary`, `features`, `fixes`, `breaking`) is shown to the user for every skipped version. Release notes are derived from the same block.

### 3.3.1 Packaging determinism

`PluginPackager` produces the same tarball for the same files (fixed mtime/uid/gid, mode 0755, gzip header without name/time), recorded as `sha256:<hex>` in `package.json`. The release tool reuses the SAME packager, so the release asset is byte-identical to what `GET /plugins/artifacts/...` serves, and the device verifies the checksum (device side, module 03).

### 3.4 Release flow (`release-plugin.yml`)

`git tag plugin/<id>/v<X.Y.Z>` pushed -> the workflow requires the commit to be on the default branch, runs `pai-sync-versions`, `pai-check-plugin-versions --no-git`, `pai-validate-manifests`, then `pai-package-plugin <tag> --out dist` (`parse_tag` + `package_release`: folder, tag and manifest versions must agree; one `<id>-<ver>-<platform>.tar.gz` per platform, `SHA256SUMS`, `RELEASE_NOTES.md` from the changelog with a "Requires" section from `minPaiVersion`/`minAppVersion`). It also builds a registry bundle `<id>-<ver>-registry.tar.gz` of the whole version folder and a `component.json` update descriptor (`pai-update-tool describe`, from the `pai-device` package) and publishes the GitHub release. `parse_tag` takes the plugin id from the tag, so the tag id must be the FOLDER name (`files`, `computer_control`), not the manifest id (`files_android`).

### 3.5 `scripts/bump_plugin.py`

Intended: copy the highest version folder to a new version, bump `manifest.version`, optionally commit and call `POST /plugins/system/reload`. It is written for an older layout and does not work with the current one (section 5).

## 4. Implementation status

Partially Implemented. Verified (2026-12-11): `tests/plugins/test_version_policy.py` (25 tests: policy parsing, drift/write, manifest rules, immutability, higher-version, changelog, git failures, CLI exit codes and GitHub annotations, plus the real repository) and `test_plugin_versions.py` (10) pass inside the 408-test run; both CLIs were run against the real tree. Not tested: `pai/plugins/release.py` (no test file references `parse_tag` or `package_release`), `scripts/bump_plugin.py`, the GitHub workflows.

## 5. Known limitations

- **`scripts/bump_plugin.py` is broken for the real layout (confirmed by running it on a copy of `docker_server` in a scratch directory).**
  - Its default `--registry` is `plugin_registry`, but plugins live in `plugin_registry/plugins`; without `--registry plugin_registry/plugins` it answers "plugin not found".
  - It reads `<new_version>/manifest.json`; manifests are at `<version>/<platform>/manifest.json`. With the right registry it copies the folder, prints "error: manifest missing in .../1.0.1" and removes the copy.
  - `check_released` and the CLAUDE.md both tell contributors to use it ("publish a new version: `python scripts/bump_plugin.py <id> patch`"). Fix: iterate platform folders, set `version` (and add `changelog.summary`) in each manifest, default the registry to `plugin_registry/plugins`.
  - `--reload-backend` calls `POST /plugins/system/reload`, which fails in-flight install operations (see [plugin_lifecycle.md](plugin_lifecycle.md)) and prints "0 plugins".
- Binaries are committed again for every version even when unchanged: `shell` 1.0.0, 1.0.1 and 1.0.2 share one `libpai_shell.so` (same sha256), `desktop` 1.2.0 to 1.2.2 share `libpai_desktop.so`; 48 `.so`/`.dex` files, about 6.8 MB, in git. Immutability makes this the expected cost of a patch bump, but nothing deduplicates it.
- `versioning.check_manifests` builds a `seen` dictionary that is never read (dead code).
- The `immutable` setting and CLAUDE.md contradict the development working agreement (3.2).
- Plugin `minPaiVersion` is "0.4.0" in nearly every manifest while the runtime is 1.0.0; the field is satisfied but no longer carries information.
- No rollback or automatic update mechanism; a user-initiated install of any registry version is possible.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
