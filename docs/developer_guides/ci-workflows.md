# CI and workflows

Everything GitHub Actions does for this repo lives in `.github/workflows/`. This page says what each workflow is for,
when it runs, what it needs, and how to read a failure.

> `.gitignore` ignores `.github/*` but re-includes `.github/workflows/` and `.github/dependabot.yml`, so a new
> workflow file is picked up by a normal `git add`.

## At a glance

| Workflow | Runs on | What it checks or does |
|---|---|---|
| `tests` | push and PR to `main` / `voice-enabled-features` (path-filtered) | backend tests, the admin UI's JS unit tests, consent and leak tests |
| `versions` | push and PR (path-filtered) | version copies match `pyproject.toml`, config YAML is valid, plugin version rules |
| `plugin-manifests` | push and PR (path-filtered) | every plugin manifest is valid and packages deterministically |
| `plugin-interface` | push and PR to `main` only (path-filtered) | the plugin ABI contract and conformance vectors |
| `update-tests` | PR and push (path-filtered) | the update library's tests (`device/tests/update`) |
| `commit-messages` | PR to `main` / `voice-enabled-features` | commit messages and the PR title follow the convention |
| `docker-backend` | after `tests` succeeds on a push to `main` | builds the backend image and pushes it to `ghcr.io` |
| `release-components` | a tag `app/v*`, `backend/v*`, `agent/v*`, `service/*/v*` | builds and publishes one component as a GitHub release |
| `release-plugin` | a tag `plugin/<id>/v*` | publishes one plugin version as a GitHub release |
| `update-manifest` | a release is published, weekly, or manually | signs the per-channel update manifests |

The first six are the **checks** that gate a change. The last four **publish** things.

## The checks

### `tests`
- Installs CPU-only PyTorch (the default wheel is several GB of CUDA libraries), then `pip install ./device` (the
  `pai-device` package is a local `uv` workspace member and is not on PyPI), then `pip install -e ".[dev]"`.
- Runs three separate pytest processes:
  1. **Backend tests**: `pytest tests`, ignoring `tests/leaks`, `tests/consent`, `tests/memory/test_memory.py` and
     `tests/tasks/test_task_fail_undelivered.py`. It also runs the admin UI's JS unit tests, which need Node 22.
  2. **Consent tests**: `pytest tests/consent`, in its own process because its `conftest.py` clashes with the other
     `conftest.py` files when they share one run.
  3. **Memory-growth tests**: `pytest tests/leaks`, in its own process because it measures process-wide heap growth and
     is order-sensitive.
- Tests that start the app need settings to exist. The workflow sets throwaway values for `SECURITY__JWT_SECRET`,
  `SECURITY__ENCRYPTION_KEY`, `LLM_PROVIDERS__AIROUTER__API_KEY` and `PAI_LLM_AIROUTER_KEY` at job level. They are not secrets.
  The JWT value must be at least 32 characters: the app refuses to start with a shorter one.
- Only runs when something that can affect the tests changed: `src/**`, `tests/**`, `device/**`, `prompts/**`,
  `config/**`, `pyproject.toml`, `uv.lock`, `scripts/**` (except `check_commit_msg.py`) and the workflow itself.
  A change to docs only, or to `frontend/**` or `plugin_registry/**` only, does not start it.

### `versions`
`pyproject.toml` (`[tool.pai.versions]`, `[tool.pai.plugins]`) is the single source of truth for versions. This
workflow fails when:
1. a copy drifted: `pai/version.py`, `[project].version`, `manifest.schema.json`, `frontend/pubspec.yaml`,
   `frontend/lib/core/app_version.dart`. Fix: `pai-sync-versions --write`.
2. `config/*.yaml` has a key that is not a field of the config models (`pai-validate-config`).
3. a manifest does not match those versions, a **released** plugin version was changed (it must be a new version),
   a new version is not higher than the old ones, or an update has no `changelog.summary`
   (`pai-check-plugin-versions`; bump with `python scripts/bump_plugin.py <id> patch`).

It installs only the light tooling (`.github/requirements-tools.txt` plus `./device`), not the full runtime.

### `plugin-manifests`
Validates every plugin manifest in three layers (JSON Schema, Pydantic models, the packager) and checks each plugin
version packages the same bytes every time. `src/pai/plugins/manifest.schema.json` and the Pydantic models must change
together; `tests/plugins/test_manifest_schema.py` fails on drift.

### `plugin-interface`
Runs the language-neutral conformance vectors against the Python reference plugin and checks the C ABI header has a
single definition. Separate from `tests` because `tests` ignores `plugin_registry/**`.

### `update-tests`
Runs `device/tests/update` for the update library. It also runs on changes to its own workflow and to
`frontend/test/updates/**`.

### `commit-messages`
Two jobs, `commits` and `pr-title`, run `scripts/check_commit_msg.py`. The format and allowed types and scopes are in
`CLAUDE.md` under "Commit messages". Because merges are squash-only, the **PR title** becomes the commit message on the
branch, so it matters most.

## The publishing workflows

These are covered step by step in [`update-setup.md`](../installation/update-setup.md). In short:

```
git tag agent/v1.0.1-dev.1 && git push origin agent/v1.0.1-dev.1
   └─► release-components   builds the artifacts, creates the GitHub release, uploads component.json
        └─► update-manifest   (release event) signs dev.json / beta.json / stable.json
                              needs the `update-signing` environment and your approval
```

- `release-components` refuses a tag that is not the tip of the **default branch**, and (for `agent/` and `backend/`)
  a tag whose version differs from `pyproject.toml`.
- `update-manifest` is the only job that sees the signing key (`PAI_UPDATE_SIGNING_KEY`, environment
  `update-signing`). It also re-signs every week so a manifest never expires.
- `docker-backend` pushes `ghcr.io/<owner>/pai-backend:latest` (the moving tag) and `:sha-<commit>` (immutable, for
  rollbacks). It needs no secret: the built-in `GITHUB_TOKEN` can push for this repo.

## Secrets and environments

| Name | Kind | Used by | Needed for |
|---|---|---|---|
| `PAI_UPDATE_SIGNING_KEY` | **environment** secret in `update-signing` | `update-manifest` | publishing signed updates |
| `ANDROID_KEYSTORE_B64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD` | repository secrets | `release-components` (`app/` tags) | the signed Android APK |
| `GITHUB_TOKEN` | automatic | all | creating releases, pushing to `ghcr.io` |

Nothing else needs a secret. The test workflows use throwaway values written in the workflow file.

## Reading a failure

| Failed step | Likely cause | What to do |
|---|---|---|
| `tests` → install | a dependency cannot be resolved | check `pyproject.toml`; `pip install ./device` must come before `pip install -e ".[dev]"` |
| `tests` → `ImportError ... greenlet` | SQLAlchemy 2.1 does not install `greenlet` by itself | keep `sqlalchemy[asyncio]` in `pyproject.toml` |
| `tests` → exit code 4, no tests ran | an import error in a `conftest.py` | read the first error in the log, not the last line |
| `tests` → app tests fail to start | missing or short `SECURITY__JWT_SECRET` | use a value of at least 32 characters |
| `tests` → one test fails, passes alone | an order dependency or a timing race | see [`testing.md`](testing.md) |
| `versions` → drift | a version copy is out of date | `pai-sync-versions --write`, commit |
| `versions` → released plugin changed | you edited an already released plugin version | `python scripts/bump_plugin.py <id> patch`, add `changelog.summary` |
| `commit-messages` | type or scope not allowed, or a capital letter, or a trailing period | reword; for a PR title, edit the title |
| a workflow does not start at all | its YAML is invalid, or a path filter excluded your change | open the Actions tab: invalid YAML shows as a failed run with the file name |
| `release-components` → tag check | the tag is not the default branch tip | merge first, then tag the latest commit |

## Path filters and required checks

A workflow skipped by a path filter reports **no status**. If a check is marked *required* in branch protection, a PR
that skips it waits at "Expected, waiting for status" and cannot merge. Either keep path filters off required checks,
or make the filter apply inside the job instead. `commit-messages` has no path filter on purpose, so it can be required.

## Dependabot

`.github/dependabot.yml` opens weekly update PRs for GitHub Actions, the Python dependencies (`/`) and the Flutter
dependencies (`/frontend`). A merged Python bump changes `pyproject.toml`; regenerate `uv.lock` with `uv lock` so
`uv sync` matches what CI installs with pip.

## Running the same checks locally

```bash
pai-sync-versions && pai-check-plugin-versions        # what `versions` runs
pai-validate-config && pai-validate-manifests plugin_registry/plugins
python3 scripts/check_commit_msg.py --range "origin/voice-enabled-features..HEAD"
```
See [`testing.md`](testing.md) for the test commands and the environment they need.
