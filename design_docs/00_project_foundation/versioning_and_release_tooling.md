# Versioning and release tooling

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FND-004 |
| Title | `[tool.pai.versions]`, `pai-sync-versions`, the plugin version policy and the CI workflows that enforce them |
| Module | [00 Project foundation](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented; tooling not run in this audit (no `tests/plugins/test_version_policy.py` run; it belongs to the plugin module's evidence) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [project_layout_and_tooling](project_layout_and_tooling.md), [plugin versioning and release](../02_plugin_system/plugin_versioning_and_release.md), [ISSUES.md](../ISSUES.md) (ISS-0033, ISS-0042) |
| Implementation references | `pyproject.toml` (`[tool.pai.versions]`, `[tool.pai.plugins]`), `src/pai/plugins/versioning.py`, `src/pai/version.py`, `.github/workflows/versions.yml` |

## 2. Problem

Four things carry versions independently (backend/runtime, manifest schema, Flutter app, each plugin). Copies of those numbers drifted before; one place must be the source and CI must fail on drift.

## 3. Current implementation

**Single source** (`pyproject.toml`): `[tool.pai.versions]` has `runtime = "1.0.0"`, `manifest_schema_min = 1`, `manifest_schema_max = 2`, `min_supported_app = "1.0.0"`, `app = "1.0.0"`.
`[tool.pai.plugins]` has `registry = "plugin_registry/plugins"`, `manifest_name`, `tag_format = "plugin/{id}/v{version}"`, `immutable_released_versions = true`, `require_changelog_on_update = true`, `base_ref = "origin/main"`.

**`pai-sync-versions [--write] [--github]`** (`versioning.sync`): compares each copy by regex and, with `--write`, rewrites it. Targets: `src/pai/version.py` (`RUNTIME_VERSION`, `MANIFEST_SCHEMA_MIN/MAX`, `MIN_SUPPORTED_APP_VERSION`),
`[project].version` in `pyproject.toml` (= runtime), `schemaVersion` minimum/maximum in `src/pai/plugins/manifest.schema.json`, `frontend/pubspec.yaml` (before `+build`), `frontend/lib/core/app_version.dart` (`kAppVersion`). A missing target file is reported as drift.

**`pai-check-plugin-versions [--base]`** (`check_manifests`, `check_released`): a version is `X.Y.Z`, lives at `<registry>/<id>/<version>/<platform>/`; folder name equals manifest `version`; a manifest may not require a runtime/app newer than the repo's; a version that exists on `base_ref`
is immutable (any file change must be a new version); a new version must be higher than every existing one and an update must carry `changelog.summary`. Git is read through `_git`.

**Related commands**: `pai-package-plugin` (`pai.plugins.release:main`), `pai-validate-manifests <path>` (`pai.plugins.manifest_install:main`), `bump-plugin` (`scripts.bump_plugin:main`, see limitations).

**Working agreement**: the repository owner currently edits released plugin versions in place during development (memory note "plugin versions mutable in dev"), while CI still enforces immutability (ISS-0042).

## 4. Status with evidence

Implemented. I read `versioning.py` (sync, targets, policy, check functions, mains) and `pyproject.toml`; I did not run `pai-sync-versions`, `pai-check-plugin-versions` or the version tests in this pass.

## 5. Known limitations

- (Fixed 2026-12-14, ISS-0069: the entry point is now `pai.plugins.bump:main`.) It used to be `scripts.bump_plugin:main`, pointing at the repo-root `scripts/` folder, but `[tool.setuptools.packages.find]` uses `where = ["src"]` and there is no `src/scripts`, so the console script cannot import its module from an installed package (works only from a checkout with the repo root on `sys.path`). Confirmed 2026-12-11: running `.venv/bin/bump-plugin --help` from `/tmp` fails with `ModuleNotFoundError: No module named 'scripts'` (`scripts/` has no `__init__.py` and is outside `src`). Separate from ISS-0033 (the script's own bug).
- `sync` regexes assume the first `version = "..."` line in `pyproject.toml` is `[project].version`; reordering the file would silently retarget it.
- A pre-release app build: `[tool.pai.versions] app` stays plain `X.Y.Z` (the version being prepared); `frontend/pubspec.yaml` and `kAppVersion` may carry a pre-release of exactly that version (`1.0.1-dev.1`, `-beta.N`, `rcN`), which `sync` treats as in sync and `--write` never rewrites. The release workflow requires those two to equal the tag, so a dev release is: set `app` to the target version, set both files to the pre-release, tag `app/v<pre-release>`. Promoting it to stable means editing both files to the plain version by hand. `.postN` is not accepted.
- The runtime version `1.0.0` is also the `[project].version`; there is no separate package version.
- `manifest_schema_max = 2` has no documented meaning for schema 2 (ISS-0046).

## 6. Tests

Pre-release handling: `tests/plugins/test_version_policy.py` (`test_a_prerelease_of_the_app_version_is_in_sync`, `test_a_prerelease_of_another_version_is_drift_and_write_fixes_it`). Not run in the audit: `tests/plugins/test_version_policy.py`, `tests/plugins/test_manifest_schema.py` (named in CLAUDE.md; plugin module).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-13 | 1.1 | `sync` accepts a pre-release of the policy's app version in `pubspec.yaml` / `kAppVersion` | `app/v1.0.1-dev.1` could not be tagged: the workflow needs the files to equal the tag, the sync check needed plain `X.Y.Z` (ISS-0284) |
