# Coding standards and their enforcement

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FND-008 |
| Title | Repository-wide coding standards, agent instructions and the lint/type ratchet |
| Module | [00 Project foundation](README.md) |
| Status | Approved |
| Implementation status | Implemented; ruff ratchet and tests run, mypy baseline generated, CI workflow not yet run on GitHub |
| Created / Updated | 2026-12-13 / 2026-12-13 |
| Version | 1.0 |
| Related | [project_layout_and_tooling](project_layout_and_tooling.md), [versioning_and_release_tooling](versioning_and_release_tooling.md), [ISSUES.md](../ISSUES.md) |
| Implementation references | `AGENTS.md` (+ nested), `docs/developer_guides/coding_standards.md`, `CLAUDE.md` "Coding standards", `pyproject.toml` `[tool.ruff*]` `[tool.mypy]` `[dependency-groups]`, `scripts/lint_ratchet.py`, `scripts/lint_baseline/`, `.githooks/pre-commit`, `.github/workflows/code-standards.yml`, `.editorconfig`, `tests/utils/test_lint_ratchet.py` |

## 2. Problem statement

No coding standard was written down or enforced. `black` (100 columns) and `mypy --strict` were configured in `pyproject.toml`
but neither was installed, in the dev group, in CI or in docs, so nothing ran. Measured on 2026-12-13: 939 of 1,003 Python files are
not in `ruff format` style; 6,421 lines in `src` exceed 100 columns (1,427 exceed 120); mypy strict reports 1,945 errors in 287
files; ruff's selected rules report 11,145 findings. An untracked, generic `AGENTS.md` did not mention the repo's boundaries.

## 3. Goals and non-goals

Goals: one written standard for agents and people (naming, Pydantic data contracts, enums, constants, annotations, docstrings,
comments, loguru logging, error handling, tests); automated enforcement that does not need a mass rewrite; compatibility with
the architecture rules already in `CLAUDE.md`.

Non-goals: fixing existing violations, reformatting the repo, a Dart/JS linter change, making mypy a blocking CI check (see 7).

## 4. Design

- **Documents.** `AGENTS.md` (mandatory rules, one page of tables and bullets), `docs/developer_guides/coding_standards.md` (detail,
  examples, rollout, known gaps), a short `CLAUDE.md` section that points to them, nested `AGENTS.md` for `device/`, `frontend/`,
  `tests/`, `prompts/`, `plugin_registry/` (rules that differ there: no `pai` imports, Dart layering, fixtures, prompt versioning,
  immutable plugin versions). Candidates not created yet: `src/pai/security/` and `src/pai/memory/` (guard invariants).
- **Tools.** ruff replaces black (lint + format, one pinned tool, `ruff==0.17.7`), mypy `2.4.1` is pinned with the `pydantic.mypy`
  plugin. Line length is 120, the width the code uses. Selected ruff rules: `E4 E7 E9 F B I UP T20 BLE S110 S112 ANN D100 PLR2004 RUF`;
  ignored: `B008` (FastAPI `Depends`), `ANN401` (reviewed by hand), `RUF001-3`. Tests, scripts and `cli*.py` have lighter per-file ignores.
- **Ratchet** (`scripts/lint_ratchet.py`, standard library only). `scripts/lint_baseline/{ruff,mypy}.json` store findings per file per
  rule. A run fails when a (file, rule) count is above its baseline, so new files must be clean and fixes never fail.
  `--update` rewrites the baseline and refuses a rise unless `--allow-growth`. A tool that produces no output is an error, not "clean".
  `format-new` runs `ruff format --check` only on files ADDED in the index or since a ref, because the legacy files are not formatted.
- **Hooks and CI.** `.githooks/pre-commit` (ruff ratchet on staged files + format of added files; skips with a message if ruff is not
  installed). `code-standards.yml`: job `ruff` (blocking once marked required), job `mypy` (`continue-on-error`).

## 5. Alternatives rejected

- Enforce `ruff format`/`mypy` everywhere now: fails on 939 files / 1,945 errors; would be disabled.
- `# noqa` or per-file-ignore every existing finding: 11,000 edits, hides the debt. A count baseline keeps it visible.
- `pre-commit` framework: a new dependency; the repo already uses `.githooks` (`core.hooksPath`).
- Keep black: contradicts the code's width, adds a second formatter next to ruff.

## 6. Verification (2026-12-13)

- `.venv/bin/python scripts/lint_ratchet.py ruff` -> `no new findings` (baseline 11,145 findings in 804 files).
- Probe: a new file with an unused import, an unannotated function and a `print` fails with the findings listed; an existing file with
  legacy findings passes.
- `.venv/bin/python -m pytest tests/utils/test_lint_ratchet.py -q` -> 9 passed.
- `scripts/lint_ratchet.py mypy --update --allow-growth` -> baseline 1,945 findings in 287 files (about 2.5 minutes).
- Not run: the GitHub workflow itself and the pre-commit hook inside a real commit.

## 7. Known limitations and follow-ups

- The mypy baseline was produced with the local `.venv`; CI installs through pip and may resolve other versions, so the `mypy` job is
  advisory until it is stable there. Then remove `continue-on-error`.
- The ratchet covers `src`, `device/src`, `tests`, `device/tests`, `scripts` (mypy: `src/pai`). `plugin_registry` Python and
  `frontend` are not covered (Dart has `flutter analyze`).
- Counts are per (file, rule): fixing one finding and adding another of the same rule in a file nets to zero and passes.
- `tests.yml` installs `pip install -e ".[dev]"`, but there is no `dev` extra (ISS-0274).
- `pai/utils/errors.py` is empty although CLAUDE.md describes an error hierarchy; 81 exception classes live in their modules.
- Mechanical cleanups that are safe as separate PRs: `ruff --fix --select UP,I` per package, then `ruff format` per package.

## 8. Pilot cleanup: `src/pai/config` (2026-12-13)

First package brought fully under the standard, to show what a cleanup change looks like.

- Mechanical: `ruff check --fix` (272 findings: legacy typing, import order, unused imports) and `ruff format` on all 40 files.
- By hand: module docstrings for 25 modules (checked against each module's real fields); `_build` parameters typed; a lambda
  became a named function; `reload.py` boundary `except Exception` blocks now log and carry a reasoned `noqa`; unused locals removed;
  `strict.py` (the `pai-validate-config` command) is allowed to print; typing fixes in `model_registry.py` and `strict.py`
  (variables reused across types, `Any` returns, `type` -> `type[BaseModel]`); the empty, unreferenced `environment.py` deleted.
- Result: ruff 301 -> 0 findings in the package; mypy 30 -> 18 (import stubs for `yaml`/`pai_update`, and 14 `json_schema_extra`
  list-invariance errors in `models/voice.py` that need the catalogue helpers retyped). Repo totals: ruff 11,145 -> 10,844,
  mypy 1,945 -> 1,933.
- Verified: `tests/config tests/llm tests/server tests/utils tests/prompts tests/security` 418 passed; one failure,
  `tests/config/test_config_yaml.py::test_the_shipped_config_and_registry_validate`, fails the same way before the change (the local
  config has an unknown `voice.tts` key). Whole suite not run.
- Found, not fixed: `src/pai/api/routes/files.py` and `scripts/setup_db.py` do `from pai.config import config`, a name `pai.config`
  has never exported.

## 9. Cleanup batch 1: utils, session, text, vision, notifications, models (2026-12-13)

- Same recipe as the pilot (`ruff --fix`, `ruff format`, docstrings and types by hand). Ruff 48 -> 0 in the six packages; mypy 36 -> 8
  (7 in the dead `models/` stubs, 1 for the untyped `firebase_admin`). Repo totals: ruff 10,805, mypy 1,917.
- Behaviour-relevant edits: `SessionManager.initialize/shutdown` are now `async` as the `Lifecycle` contract requires (nothing called
  them); `pai/models/user.py` imported nothing for `declarative_base` and could not be imported (now fixed; the stubs are still unused
  except by the also-broken `scripts/setup_db.py`); `push_models.py` imports `Base` from where it is defined
  (`pai.storage.database`); `summarize_text(raw: object)` states that it validates its input; the empty `utils/errors.py` was deleted
  and CLAUDE.md's description of `utils/` corrected.
- Tests: 879 passed over `tests/{notifications,vision,documents,plugins,storage,utils,common,tasks,server}`; the single failure
  (`tests/storage/test_database_backends.py`) is `ModuleNotFoundError: asyncpg` in this venv, not related to the change.

## 10. Cleanup batches 2 to 4 and frontend (2026-12-13)

- **Scope**: every package under `src/pai`, `device/src`, `device/tests`, `scripts`, `tests` and the Flutter `frontend` was cleaned with the same recipe as the pilot (ruff `--fix`, `ruff format`, hand-fixed docstrings, annotations, `print` to loguru, `raise ... from`, narrowed `except`). Behaviour was not changed on purpose; the full suite gives the same result as before the cleanup (4385 passed; 3 failures and 15 errors that were already there: no `asyncpg`, a local `voice.tts` key rejected by the config schema, a stale `VoiceConfig.model_construct(tts=...)` test).
- **Ratchet**: ruff baseline went from 11,145 to 14 tolerated findings. Tests now ignore `F811`, `E402`, `E731` per file (pytest fixture-by-import, `sys.path` setup, small lambdas). The mypy baseline went from 1,945 to 478 findings. Annotating untyped functions made mypy check their bodies and exposed about 23 latent findings (an Optional used without a guard, `rowcount`, callable signatures) in `api/routes/plugins.py`, `voice.py`, `app_context.py`, `orchestration/{orchestrator,status_bridge,device_selector}.py` and `builtins/assist.py`; they were fixed by hand (guards, honest `Optional` types, `DeviceManager.send` accepting a dict), not suppressed. On CI the mypy job additionally saw `import-not-found` for `piper` and `vosk` (the `voice-local` extra is not installed there); a `[[tool.mypy.overrides]]` entry now ignores those two missing imports.
- **FastAPI lesson**: a handler's return annotation becomes its `response_model` when the decorator has none. On `status_code=204` routes a non-None annotation breaks the import. Use `-> None` plus `response_model=None` for 204 and `response_model=None` for plain dict/response returns. A route dump compared against HEAD (299 routes) found only the four documents upload routes registered through `add_api_route`; fixed.
- **Frontend**: `dart format` at 120, `dart fix` (curly braces, unused imports). `flutter analyze` has 127 infos, 125 of them `deprecated_member_use` (Material migration, left alone because it changes dependencies). `flutter test`: 1164 passed.
- **Findings to look at** (not changed): `security/manager.py` two `except Exception` blocks that fail OPEN (`_device_path_policy`, `confirmation_info`); `from pai.config import config` in `api/routes/files.py` and `scripts/setup_db.py` (name is not exported; `files.py` already fails to import at HEAD); `devices/__init__.py` `__all__` typo; `plugins/manager.get_device_config` tuple order; `plugin_manager.operations` Optional used unguarded.

## Change history (2026-12-22, low-severity issue sweep)

- ISS-0274 fixed: CI installs the `dev` dependency group (`pip install --group dev`), not a non-existent extra.
- ISS-0276 / ISS-0277 fixed: dead `api/routes/files.py` deleted, `scripts/setup_db.py` uses `load_config()`, `devices.__all__` typo corrected; `tests/utils/test_import_integrity.py` imports every router module and checks every package's `__all__`.
- ISS-0278 open: 64 files are not `ruff format`-clean; widen the CI gate in a dedicated formatting change.
