# Project layout, entry points, CI and shared utilities

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FND-005 |
| Title | Repository layout, `pyproject.toml` entry points, CI workflows, and the small shared packages (`utils`, `models`) |
| Module | [00 Project foundation](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented; several unused/broken leftovers (section 5) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [configuration_system](configuration_system.md), [versioning_and_release_tooling](versioning_and_release_tooling.md), [lifecycle_and_manager_pattern](lifecycle_and_manager_pattern.md), [docs/developer_guides/ci-workflows.md](../../docs/developer_guides/ci-workflows.md) |
| Implementation references | `pyproject.toml`, `device/pyproject.toml`, `.github/workflows/*.yml`, `src/pai/utils/`, `src/pai/models/`, `scripts/` |

## 2. Problem

Newcomers need to know what lives where, which commands exist, and which checks run on a change.

## 3. Current implementation

**Layout**: backend package `src/pai/` (packages are listed in CLAUDE.md; one design-docs module per area under `design_docs/`), the SEPARATE device package `device/` (`pai-device`, import name `pai_device`, imports nothing from `pai`; the root project depends on it as a uv workspace member
for the embedded agent), Flutter app `frontend/`, plugin registry `plugin_registry/`, prompts `prompts/`, config `config/`, `docker/`, `scripts/` (shell and Python helpers), `tests/` (one folder per area) and `docs/`.
Python is `>=3.12`; packaging is setuptools (`where = ["src"]`), dependencies managed by uv with a CPU-only torch index on Linux. Dev group: black, pytest, pytest-asyncio, pytest-cov; `[tool.mypy]` is strict but not enforced by CI (no mypy workflow).

**Root entry points** (`pyproject.toml [project.scripts]`): `pai` (`pai.main:main`), `pai-provisioner`, `bump-plugin`, `pai-validate-manifests`, `pai-package-plugin`, `pai-sync-versions`, `pai-check-plugin-versions`, `pai-validate-config`, `pai-migrate-sqlite-to-postgres`.
**Device entry points** (`device/pyproject.toml`): `pai-server` (`pai_device._entry:main`) and `pai-device` (`pai_device.cli:entry`) are the DEVICE agent, not the API; plus `pai-update-launcher`, `pai-updater`, `pai-desktop-update`, `pai-update-tool`.
`pai-validate-manifests` needs a path argument (ISS-0043). In this checkout's `.venv/bin`, `pai`, `pai-provisioner` and `pai-migrate-sqlite-to-postgres` do not exist (the editable install predates those entries): CLAUDE.md's `.venv/bin/pai` needs `uv sync` first.

**CI workflows** (`.github/workflows/`; names and purpose only):

| Workflow | Purpose |
|---|---|
| `tests.yml` | backend pytest, admin-UI JavaScript tests, Flutter analyze and tests; a `changes` job skips the side a diff does not touch; also runs `tests/consent` and `tests/leaks` steps |
| `versions.yml` | `pai-sync-versions --github`, plugin manifest/version policy, `pai-validate-config` |
| `plugin-manifests.yml` | schema + Pydantic + packaging checks of every plugin manifest |
| `plugin-interface.yml` | language-neutral plugin conformance vectors and C ABI header single-definition check |
| `release-plugin.yml` | publish one plugin version as a GitHub release from a `plugin/<id>/v<version>` tag |
| `release-components.yml` | publish one component (app, backend image + wheel, device agent, service) from a tag |
| `update-manifest.yml` | build and sign per-channel update manifests (the only job that sees the signing key) |
| `update-tests.yml` | device updater tests (`device/tests/update`) |
| `docker-backend.yml` | build and push the backend image to ghcr after `tests` pass on main |
| `commit-messages.yml` | enforce Conventional Commits on PR commits and PR title (`scripts/check_commit_msg.py`) |
| `workflow-lint.yml` | actionlint on workflow changes |

(Header comments and `run:` lines were read; the full job graphs were not audited. `docs/developer_guides/ci-workflows.md` exists and was not checked.)

**Small shared packages**
- `pai/utils/sqlite_path.py`: `sqlite_path(url_or_path)` turns `sqlite+aiosqlite:///./x.db` into a filesystem path (used by the long-term and episodic memory stores); other URL schemes raise.
- `pai/utils/structured.py`: `parse_structured` accepts a dict/list that arrived as JSON or Python-repr text from an LLM (JSON first, then `ast.literal_eval`: literals only, 100 000 chars max) (used by the goal decomposer and schedule builtin).
- `pai/utils/helpers.py`: `get_date()` returns the current time in `Asia/Kolkata` (docstring says "UTC as a string"); used as the default timestamp of device and consent models.
- `pai/utils/errors.py` is an EMPTY file (CLAUDE.md describes `utils/` as "Logger helpers, error hierarchy, misc utilities"; there is no error hierarchy and no logger helper there). `common/constants.py` is empty too.
- `pai/models/` (`user.py`, `task.py`, `event.py`, `memory.py`): four SQLAlchemy declarative classes. `user.py` and `task.py` fail on import (`NameError: name 'declarative_base' is not defined`; I ran `import pai.models.user`/`task`/`event`/`memory`: two failed, `task.py` because it imports `user.py`). Nothing in `src/` or `tests/` imports `pai.models` (grep). The real ORM models live in `pai/storage/models.py`.

## 4. CLAUDE.md claims checked

| Claim | Result | Evidence |
|---|---|---|
| `pai-server` / `pai-device` is the DEVICE agent entry point | Confirmed | `device/pyproject.toml:73-74` |
| `utils/` = "Logger helpers, error hierarchy, misc utilities" | **Contradicted** | `src/pai/utils/errors.py` is 0 bytes; no logger helper |
| `models/` = "Shared Pydantic API models" | **Contradicted** | `src/pai/models/*.py` are broken SQLAlchemy stubs, not Pydantic, and unimported |
| `tests/utils/test_timezone.py` is in the "always-runnable subset" | **Contradicted** | the file is a print script with no test function: pytest collects 0 tests from it |
| "Everything passes in ONE process: about 1660 tests" | Not checked (whole suite not run, per instructions) | n/a |

## 5. Known limitations

- Dead or broken leftovers: `pai/models/*`, `pai/utils/errors.py`, `common/constants.py`, the unused lifecycle batch helpers ([lifecycle doc](lifecycle_and_manager_pattern.md)).
- `get_date()` is mislabelled and returns IST while other code stores UTC; mixed timezone defaults on device/consent records (needs verification of how they are compared).
- `bump-plugin` console script fails outside a checkout ([versioning doc](versioning_and_release_tooling.md)).
- `[tool.mypy]` strict settings are declared but never run in CI, and the codebase is not annotated for them.
- No `tests/core`, `tests/session`, `tests/models`; `tests/utils` holds only the non-test script.

## 6. Tests

`.venv/bin/python -m pytest tests/common tests/utils tests/prompts tests/config -q -p no:cacheprovider` -> 204 passed, 6 warnings (8.6 s). The `tests/utils` entry contributes no tests.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

## Change history (2026-12-22, low-severity issue sweep)

- ISS-0070 fixed: the unused `pai/models/user.py` and `task.py` stubs are deleted; `scripts/setup_db.py` creates the real schema.
- ISS-0072: `tests/utils/test_timezone.py` is now a real test; the other claims of the row were already stale.
