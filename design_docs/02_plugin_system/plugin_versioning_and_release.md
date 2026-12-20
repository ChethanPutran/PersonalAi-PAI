# Plugin Versioning and Release

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-005 |
| Title | Version policy, immutability, release packaging, bump tooling |
| Module | [02 Plugin system](README.md) |
| Status | Approved (documents the system as built) |
| Implementation status | Partially Implemented (policy checks verified; `bump-plugin` fixed for the real layout (2026-12-14, `pai.plugins.bump`); `pai-package-plugin` has no test) |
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
- `check_released` (git, against `base_ref` via `merge-base`): any added/modified/deleted file in a version folder that exists on the base is `released-version-immutable` (untracked files count); a whole released version removed is flagged; a new version must be higher than every existing one; an update to an existing plugin needs `changelog.summary` in every platform manifest. Switchable off in `pyproject.toml`. A new version folder may not hold a pytest file (`test_*.py`, rule `no-tests-in-version-folder`, `VERSION_FOLDER_TEST_GLOB`): no CI job runs tests there, so they rot (ISS-0347); tests go under `plugin_registry/tests/plugins/<id>/`. Released folders that already ship one are left as they are (immutable); the rule has no exemption list. Since ISS-0389 the NEWEST version of `computer_control` (Linux 1.0.6), `input` (1.0.4) and `screen` (1.1.4) carries none (their tests run from `plugin_registry/tests/plugins/<id>/`); only `desktop` 1.2.5 still does, its tests already ported (ISS-0347).
- Ran 2026-12-11: `pai-check-plugin-versions --no-git` -> "plugin versions OK: 62 manifest(s)"; with git -> "released versions unchanged vs origin/main".
- Policy in practice: the owner has decided released versions may be edited in place during development (project memory note, 2026-11-27), whereas CLAUDE.md still states immutability as the rule. The check is still active; edits to a released folder on a branch will fail CI until either a version is bumped or the check is relaxed. This is a documented contradiction between CLAUDE.md and the working agreement, not a code defect.

### 3.3 Runtime compatibility and updates

`check_compatibility` (see [capability_discovery.md](capability_discovery.md)) gates catalog, install (HTTP 409 `incompatible_version` with code/reason/required) and routing. The registry keeps every version; `build_update_info` offers only the newest runnable version for a device and reports a newer-but-blocked one with the reason. The `changelog` block (`summary`, `features`, `fixes`, `breaking`) is shown to the user for every skipped version. Release notes are derived from the same block.

### 3.3.1 Packaging determinism

`PluginPackager` produces the same tarball for the same files (fixed mtime/uid/gid, mode 0755, gzip header without name/time), recorded as `sha256:<hex>` in `package.json`. The release tool reuses the SAME packager, so the release asset is byte-identical to what `GET /plugins/artifacts/...` serves, and the device verifies the checksum (device side, module 03).

### 3.4 Release flow (`release-plugin.yml`)

`git tag plugin/<id>/v<X.Y.Z>` pushed -> the workflow requires the commit to be on the default branch, runs `pai-sync-versions`, `pai-check-plugin-versions --no-git`, `pai-validate-manifests`, then `pai-package-plugin <tag> --out dist` (`parse_tag` + `package_release`: folder, tag and manifest versions must agree; one `<id>-<ver>-<platform>.tar.gz` per platform, `SHA256SUMS`, `RELEASE_NOTES.md` from the changelog with a "Requires" section from `minPaiVersion`/`minAppVersion`). It also builds a registry bundle `<id>-<ver>-registry.tar.gz` of the whole version folder and a `component.json` update descriptor (`pai-update-tool describe`, from the `pai-device` package) and publishes the GitHub release. `parse_tag` takes the plugin id from the tag, so the tag id must be the FOLDER name (`files`, `computer_control`), not the manifest id (`files_android`).

### 3.5 `scripts/bump_plugin.py`

`bump-plugin <folder> patch|minor|major|X.Y.Z --summary "..."` (`pai.plugins.bump`, stdlib only, also `python scripts/bump_plugin.py`; default `--registry plugin_registry/plugins`) copies the highest version folder (all platforms) to the new version, sets `version` and `changelog.summary` in every `<platform>/manifest.json`, leaves the old version untouched, does not copy the old version's `test_*.py` files (ISS-0347; fixtures and helpers are copied), and supports `--list`, `--dry-run`, `--delete-old`, `--commit`, `--reload-backend`. `--summary` is required (the release policy needs a changelog on every update). Tests: `plugin_registry/tests/registry/test_registry_tooling.py`.

## 4. Implementation status

Partially Implemented. Verified (2026-12-11): `tests/plugins/test_version_policy.py` (25 tests: policy parsing, drift/write, manifest rules, immutability, higher-version, changelog, git failures, CLI exit codes and GitHub annotations, plus the real repository) and `test_plugin_versions.py` (10) pass inside the 408-test run; both CLIs were run against the real tree. Not tested: `pai/plugins/release.py` (no test file references `parse_tag` or `package_release`), `scripts/bump_plugin.py`, the GitHub workflows.

## 5. Known limitations

- ~~`scripts/bump_plugin.py` is broken for the real layout (ISS-0033)~~ Fixed 2026-12-14: see 3.5. Remaining: `--reload-backend` calls `POST /plugins/system/reload`, which fails in-flight install operations (see [plugin_lifecycle.md](plugin_lifecycle.md)) and prints "0 plugins".
- Binaries are committed again for every version even when unchanged: `shell` 1.0.0, 1.0.1 and 1.0.2 share one `libpai_shell.so` (same sha256), `desktop` 1.2.0 to 1.2.2 share `libpai_desktop.so`; 48 `.so`/`.dex` files, about 6.8 MB, in git. Immutability makes this the expected cost of a patch bump, but nothing deduplicates it.
- `versioning.check_manifests` builds a `seen` dictionary that is never read (dead code).
- The `immutable` setting and CLAUDE.md contradict the development working agreement (3.2).
- Plugin `minPaiVersion` is "0.4.0" in nearly every manifest while the runtime is 1.0.0; the field is satisfied but no longer carries information.
- No rollback or automatic update mechanism; a user-initiated install of any registry version is possible.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document from source audit | Design docs system |
| 2026-12-14 | 1.1 | `bump-plugin` rewritten for `<folder>/<version>/<platform>/`, moved into the package; tests moved to `plugin_registry/tests` | ISS-0033, ISS-0069 |
| 2026-12-15 | 1.2 | Rule `no-tests-in-version-folder`; `bump-plugin` leaves pytest files behind; the desktop in-folder tests moved to `plugin_registry/tests/plugins/desktop` | ISS-0347 |
| 2026-12-15 | 1.3 | The `input` and `screen` in-folder tests moved to `plugin_registry/tests/plugins/input` / `screen` (`test_*_native_behaviour.py`, assertions unchanged, newest library); `input` 1.0.4 and `screen` 1.1.4 published without them (libraries byte-identical to 1.0.3 / 1.1.3, the folders copied by hand without `tests/`); `computer_control` needed no new version (Linux 1.0.6 already had no pytest file) | ISS-0389 |

## Registry tests are standalone; a structure change needs a new `schemaVersion` (2026-12-14)

- `plugin_registry/tests` imports nothing from `pai` (only `pai_device`, to run an artifact like a device does); verified in a venv without `pai`. The checks that need the backend moved to `tests/plugins/test_registry_*.py` (packager, `bump-plugin` / `pai-validate-manifests`, risk table and path parameters, and `test_registry_vs_backend.py`: the registry's own copy of the platform / device-type vocabulary and the manifest format range). tests.yml now also runs when `plugin_registry/plugins/**` changes.
- **Manifest structure changes force a version bump.** `src/pai/plugins/manifest_structure.lock.json` records the fingerprint of `manifest.schema.json` (minus the synced `schemaVersion` range) at a `schemaVersion`. `pai-sync-versions` (CI job `versions`) fails when the structure changed and `manifest_schema_max` did not rise; `--write` only refreshes the lock after the version was raised, never to hide a change. Tests: `tests/plugins/test_version_policy.py` (last four).
- **A new plugin or version needs tests (rule `new-version-needs-tests`).** `check_released` requires, for every version folder not on the base branch, a test file added or edited in the same change under `plugin_registry/tests/plugins/<plugin id>/` (policy `require_tests_for_new_versions`, `tests_dir` in `[tool.pai.plugins]`) that names every capability id of the new manifest. A stale test from an earlier release does not count. The standing form is `plugin_registry/tests/registry/test_registry_every_capability_is_tested.py`: 75 of 123 capabilities of the newest versions had no test when it started (hardware plugins: `camera_*`, `computer_control_*`, `desktop`, `input`, `phone`, `contacts`, `location`, `files_android`, ...); they are in `untested_capabilities.json`, which may only shrink.

## Lazy version loading and pruning old versions (2026-12-14)

- **Lazy loading (`PluginRegistry`).** Discovery reads each manifest's raw JSON into a small `_Meta` (id, name, version, platforms, architectures, schema version, min runtime/app) and keeps nothing else. The manifest is validated and the package built or verified only for the version the catalog serves (the newest runnable one of each plugin) and, on demand, for an older version someone asks for (`list_versions`, `get_version_info`, `get_version_manifest`, a download URL: `ensure_package`). Older versions stay loaded in a bounded warm set (`WARM_VERSIONS`, 24), oldest dropped first. Measured on the real registry (20 plugins, 62 versions): startup 3.8 s to 1.2 s cold and 2.4 s to 1.0 s with packages cached; Python heap kept after startup 4.4 MB to 1.7 MB (tracemalloc). A version whose manifest or package is broken is now noticed when it is first used (logged, skipped), not at startup, unless it is the one that would be served (then the next version is served, as before). Tests: `tests/plugins/test_registry_lazy_loading.py`.
- **`pai-prune-plugins`** (`pai/plugins/prune.py`). Lists (default) or, with `--apply`, MOVES old versions to `plugin_registry/archive/` and records them in `plugin_registry/prune.json`. Kept per plugin folder: the newest `--keep` (3), the floor (the newest version the oldest supported app, the manifest range and this runtime can still run) and every version a device has installed (`--installed FILE` or `--database-url`, from `device_plugins`); `--apply` refuses to run without one of those unless `--ignore-installed`. `pai-check-plugin-versions` accepts the removal of a version only if it is in `prune.json` (rule `prune-list` rejects a listed version still on disk or the newest one); every other removal is still `released-version-immutable`. Tests: `tests/plugins/test_prune_plugins.py`. First real run: see below.
- Not done: the downloaded package cache (`plugin_registry/.packages`) of a pruned version is not deleted; the registry is still in git (the archive keeps old folders in the repo).


### First prune run (2026-12-14)

- `pai-prune-plugins --installed <what the real devices report> --apply` moved 24 versions to `plugin_registry/archive/` and listed them in `plugin_registry/prune.json`: `browser` 1.0.1 to 1.0.5, `camera` 1.0.0 to 1.0.2, `computer_control` 1.0.0, `desktop` 1.0.0, 1.1.0, 1.2.0, `files` 1.0.0, 1.1.0, 1.1.1, 1.2.0, `files_server` 1.0.0, 1.0.1, 1.1.0, 1.1.2 to 1.1.5, `screen` 1.0.0.
- What protected the rest: the newest 3 of every plugin, the floor, and the versions devices have installed (`browser_linux` 1.0.7, `camera_android` 1.0.3, `computer_control_android` 1.0.2, `contacts` 1.0.2, `device_info` 1.0.2, `files` 1.2.1, `files_android` 1.1.2, `files_server` 1.1.6, `location` 1.0.2, `phone` 1.0.2, `shell` 1.0.2, `shell_server` 1.0.1). `pai-check-plugin-versions --base origin/main` passes (the removals are in `prune.json`).
- Tests no longer name a version that may be pruned: they take the newest (`registry_kit.latest_version`, `_newest` in `tests/plugins/test_registry_tooling.py`, `_newest_desktop_manifest` in `test_manifest_schema.py`); a test about an OLD version accepts "still on disk and unchanged" or "recorded in `prune.json`" (browser 1.0.5/1.0.6 changelog test); registry-wide counts count plugins, not versions; the ABI header check treats `plugin_registry/archive/` as superseded releases; `lint_baseline.json` lost the 5 findings of pruned manifests (the baseline test is strict). `scripts/new_android_plugin.py` takes its Gradle wrapper from the newest `camera/<v>/android` instead of `camera/1.0.0`; `plugin_registry/tests/test_plugins.sh` and the README examples no longer name pruned versions.
