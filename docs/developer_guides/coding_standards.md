# Coding standards

The conventions for every language in this repository, with examples and the reasons behind them. The short, mandatory
version for AI agents is `AGENTS.md` at the repo root; this guide is the detail behind it. Where the two differ, `AGENTS.md`
(and the nearest nested `AGENTS.md`) win.

Contents: [Scope and rollout](#scope-and-rollout) · [Python](#python) · [Dart](#dart-flutter) ·
[JavaScript](#javascript-admin-panel) · [Kotlin](#kotlin) · [Config, manifests and prompts](#config-manifests-and-prompts) ·
[Testing](#testing) · [Tooling](#tooling) · [Validating compliance](#validating-compliance) ·
[Known gaps](#known-gaps-in-the-existing-code)

---

## Scope and rollout

The code base was written before these rules, and most of it does not meet them (numbers in
[Known gaps](#known-gaps-in-the-existing-code)). The rules are therefore applied as follows:

| Code | Rule |
|---|---|
| New files | Fully compliant: lint clean, typed, documented, formatted with `ruff format`. |
| Lines you change | Compliant. |
| Rest of a file you touch | Left alone, unless fixing it is part of the task. Do not reformat a file you only edit. |
| Everything else | Not refactored as a side effect of anything. Cleanup is its own reviewed change. |

This is enforced by a **ratchet** (`scripts/lint_ratchet.py`): `scripts/lint_baseline/ruff.json` and `mypy.json` record how many
findings each file has per rule today. A check fails only if a file has more findings of a rule than its baseline, so a file
that is not in the baseline must be clean, and fixing things never fails. After you fix legacy findings, run
`scripts/lint_ratchet.py <ruff|mypy> --update` to lock the improvement in; the command refuses to record an increase.

Why not simply turn the rules on? When the standard was introduced 939 of 1,003 Python files were not in `ruff format`
style, mypy `--strict` reported 1,945 errors in 287 files, and ruff's selected rules reported 11,145 findings. A gate that
failed on all of them would have been switched off within a week; a ratchet cannot. The code under `src`, `device`,
`scripts` and `tests` has since been cleaned package by package (2026-12-13), so the ratchet now guards a much smaller gap.

---

## Python

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async), loguru. Applies to `src/pai`, `device/src`, `scripts`, `tests`.

### Naming

| Thing | Convention | Example |
|---|---|---|
| Package / module | `snake_case`, short noun | `device_selector.py` |
| Class, Protocol, enum, exception | `PascalCase`; exceptions end in `Error` | `DeviceSelector`, `PlanVerificationError` |
| Function, method, variable, parameter | `snake_case`, verb for actions | `select_device`, `capability_id` |
| Boolean | reads as a question | `is_online`, `has_grant`, `can_retry` |
| Constant | `UPPER_SNAKE_CASE`, unit in the name | `HEARTBEAT_TIMEOUT_SECONDS` |
| Enum member | `UPPER_SNAKE_CASE` | `TaskStatus.RUNNING` |
| Non-public | one leading underscore | `_build_index` |
| Type variable | short `PascalCase` | `T`, `ModelT` |
| Test file / function | `test_<module>.py` / `test_<behaviour>` | `test_denied_permission_is_never_retried` |

Avoid `data`, `info`, `obj`, `tmp`, `manager1`, single letters outside comprehensions and short loops, and abbreviations a
newcomer would not know (`cap` for capability is tolerated where the file already uses it; do not spread it).
A name that needs a comment to explain it should be renamed instead.

### Type annotations

- Annotate every parameter and return value, including `-> None`, `__init__`, `async def`, and callbacks that escape.
  `self` and `cls` are not annotated.
- Built-in generics and unions only: `list[str]`, `dict[str, int]`, `tuple[int, ...]`, `str | None`. Not `List`, `Dict`,
  `Optional`, `Union` (ruff `UP`).
- Use `Protocol` (or an ABC when behaviour is shared) for a component contract; callers depend on it, not on the concrete class.
- `Any` is a last resort and carries a reason: `payload: Any  # provider-defined JSON, validated in parse_response`. Prefer
  `object` (must be narrowed), a `TypeVar`, a `Protocol`, a `TypedDict` for a third-party dict shape, or a model.
- `# type: ignore[code]` needs the specific code and a reason on the same line.
- Use `typing.Self`, `Literal`, `Final`, `ClassVar` and `type X = ...` (3.12) where they make intent checkable.
- **FastAPI routes: the return annotation is not free.** When the decorator has no `response_model`, FastAPI uses the
  return annotation as one. So: `status_code=204` routes are `-> None` with `response_model=None` (a non-None annotation
  makes the module fail to import: "Status code 204 must not have a response body"); a handler that returns a `Response`
  or a plain dict sets `response_model=None`, otherwise the annotation starts validating and filtering the body. This
  also applies to `router.add_api_route(...)` registrations. Compare the OpenAPI before and after when you annotate routes.

```python
async def get_device(self, device_id: str, *, user_id: str) -> DeviceInfo | None:
    """Return the user's device, or None when it does not exist or belongs to someone else."""
```

### Data modelling: Pydantic first

A value that crosses a **module, process, network or storage boundary** is a Pydantic v2 model. That covers API
requests/responses, configuration, events, WebSocket frames, task and plan specs, tool and capability results, memory
records and anything persisted as JSON.

```python
# Avoid: the shape lives only in the head of whoever wrote it
def start_job(spec: dict) -> dict:
    return {"id": spec["id"], "status": "started", "device": spec.get("device")}

# Prefer
class JobSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    device_id: str | None = None
    timeout_seconds: int = Field(default=30, ge=1, le=3600)


class JobStarted(BaseModel):
    id: str
    status: JobStatus = JobStatus.STARTED


def start_job(spec: JobSpec) -> JobStarted: ...
```

Rules:

1. **Search before you create.** Models already exist in `pai/models/` (API), `pai/planning/models.py`, `pai/config/`, and each
   module's own `models.py`/`schemas.py`. Reuse or extend them. A second model for the same thing is a bug waiting to happen.
2. **Constrain fields.** Real types, `Field(ge=, le=, min_length=, pattern=)`, `Literal` or an enum for closed sets, and
   `model_validator`/`field_validator` for rules across fields. Validation belongs in the model, not scattered at call sites.
3. **`extra="forbid"` for inputs you own** (config, requests, specs) so typos fail loudly; keep `extra="ignore"` only for
   payloads from a third party that may grow.
4. **Prefer `frozen=True`** for value objects (events, specs, results). Leave it off for objects updated in place.
5. **Serialise explicitly.** `model_dump(mode="json")` / `model_validate(...)`; do not hand-build dicts that mirror a model.
   Aliases (`Field(alias=...)`) are for external wire names only.
6. **Where a `dict` is fine:** free-form untrusted data at the edge (a plugin's arbitrary JSON, a provider's raw response, a
   log record). Convert it to a model the moment it enters PAI code, and type it `dict[str, object]` rather than `dict[str, Any]`
   where possible.
7. `dataclass(frozen=True, slots=True)` is fine for small internal value holders that never serialise. Do not mix the two
   styles in one module for the same kind of thing.

### Enums, constants and magic values

**Enums** (`enum.StrEnum`; plain `Enum` only when the value is not a string) for every closed set: statuses, kinds, modes,
operation names, event and frame types, error codes.

```python
class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"

if task.status is TaskStatus.RUNNING: ...        # not: task.status == "running"
await bus.publish(Event(type=EventType.PLAN_COMPLETED, ...))   # not: type="plan.completed"
```

- Shared enums live in `pai/common/enums/` (`task`, `device`, `llm`, `permission`, `plugins`, `common`). An enum used by one
  module lives in that module. Do not duplicate an enum to avoid an import.
- The **wire value never changes** when you introduce an enum for an existing string; the enum is a typed name for it.
  Pydantic and FastAPI serialise `StrEnum` as its value.
- Do not make an enum for an **open set**: capability ids and plugin ids come from manifests, and user/model text is not a
  vocabulary. Validate those with a pattern or a registry lookup instead.
- Use `match` or a dict keyed by the enum for dispatch, with an explicit failure for an unknown member
  (`typing.assert_never`) so adding a member is a type error where it is unhandled.

**Constants and magic numbers**

- A literal that appears twice, or whose meaning is not obvious from the line, becomes a named constant. Put the unit in the
  name or a comment. Keep it next to the code that owns it; share through `pai/common/constants.py` only when several modules
  need it.
- A value an operator may want to change is **configuration**: add a field (with default and a description) to the Pydantic
  config in `src/pai/config/`, then read it from there. `pai-validate-config` rejects unknown keys.
- Not magic: `0`, `1`, `-1`, empty string, `len(x) == 0`, slices like `[:1]`, `status.HTTP_404_NOT_FOUND`, and numbers in tests
  that are the scenario (ruff skips `PLR2004` under `tests/`).
- Repeated strings: HTTP header names, config keys, JSON field names used in code, log event names, error codes, route
  fragments. Constant or enum, defined once.
- Never hardcode a secret, URL of an environment, path, port or credential. Secrets come from `.env` through the config.

### Documentation

**Module docstring** (every module; ruff `D100`): the responsibility, and what it deliberately does not do or who owns the
rest. Two to six lines is typical.

```python
"""Picks the device that runs a capability.

Pure selection logic over the registry's snapshot. It never opens connections or checks permissions: those belong to
DeviceExecutor and SecurityManager.
"""
```

**Class docstring**: the purpose and the invariant a user of the class must know (lifecycle, thread-safety, ownership).

**Function docstring**: required for public functions and methods unless the name and types say it all. First line is a
summary. Add `Args:`, `Returns:`, `Raises:` only when they carry information the signature does not (units, ranges,
what `None` means, which exception and when, side effects such as writes, events published, tasks started). Do not restate
types; they are in the signature.

```python
async def cancel(self, task_id: str) -> bool:
    """Cancel a running task.

    Returns False when the task is unknown or already finished. Publishes ``task.cancelled`` before returning, so
    subscribers see the state change before the caller does.
    """
```

Docstrings use plain sentences, no emojis, no marketing. Keep them true: a changed behaviour changes its docstring in the same
commit.

### Comments

- Say **why**, never what. Good reasons to comment: a security constraint, an ordering that matters, a performance trade-off, a
  workaround for a library or platform bug (name it and link the issue or `ISS-nnnn`), a deliberate omission, the alternative
  you rejected.
- Delete comments that restate the code, section banners inside a function, and commented-out code (git has history).
- `TODO`/`FIXME` only with an owner or tracking id (`# TODO(ISS-0123): ...`); otherwise put it in `TODO.md` or `ISSUES.md`.
- A comment that has become false is worse than none: fix or delete it when you change the line.

```python
# The planner may name a capability the user has not enabled; filtering here, not in the prompt, so a
# prompt-injected plan cannot widen what the router offers.
allowed = [c for c in plan.capabilities if c.id in self._enabled_for(user_id)]
```

### Logging

- `from loguru import logger`. It is already used by 109 modules and configured by `pai/observability/logging.py`; do not
  add stdlib `logging` to new code and do not call `logging.basicConfig`.
- Library and server code never `print()`. Command-line entry points whose output *is* stdout (`cli*.py`, `pai_update`, scripts)
  may; the lint config allows it there.
- Placeholders, not f-strings, so formatting is lazy and the message is groupable: `logger.info("task {} finished in {:.1f}s", task_id, elapsed)`.
- Levels: `DEBUG` internal detail; `INFO` lifecycle and decisions worth reading in production; `WARNING` recoverable or
  degraded; `ERROR` an operation failed; `logger.exception(...)` inside `except` to keep the traceback.
- Include the identifiers needed to find the case (request, task, device ids). Do not include secrets, tokens, passwords,
  prompts, memory contents, tool output or file contents; log sizes, ids and codes instead (`PromptGuard`, redaction rules).
- Do not log and re-raise at every layer: log where the exception is handled.

### Error handling

```python
class PlanVerificationError(Exception):
    """The plan names a capability or parameter that does not exist."""

try:
    manifest = parse_manifest(raw)
except ValidationError as err:
    raise PluginInstallError(f"manifest for {plugin_id} is invalid: {err.error_count()} errors") from err
```

- Raise specific exceptions. Define a small domain exception next to the code that raises it, deriving from a specific base
  (there is no central hierarchy: the empty `pai/utils/errors.py` was deleted, so look in the owning module first and reuse
  what exists).
- Chain with `from err` when translating, and `raise` bare to re-raise unchanged (ruff `B904`).
- Catch the narrowest type. **Broad `except Exception` is only for a boundary**: HTTP handler, WebSocket receive loop,
  background task, task runner, plugin invocation. There it must log with context (`logger.exception`) and then re-raise,
  convert to a typed failure result, or return a documented fallback. Ruff `BLE001` counts every other use.
- Never `except: pass` / `except Exception: pass` or `continue` without a comment explaining why ignoring is correct
  (ruff `S110`/`S112`).
- Expected outcomes (not found, denied, nothing to do) are return values (`X | None`, a result model with a status enum) or
  typed exceptions the caller is meant to handle; do not use exceptions as ordinary control flow.
- API routes translate domain errors into `HTTPException` with a stable code and a message that is safe to show: no
  stack traces, paths, SQL or secrets.
- Messages say what failed and what the user can do about it.

### Async and resources

- Do not block the loop: no `time.sleep`, `requests`, sync file or DB IO on request paths; use the async API or
  `asyncio.to_thread`.
- Keep a reference to every task you create, and cancel and await it in `shutdown()`. Fire-and-forget leaks tasks (ruff `RUF006`).
- Use `async with` / `contextlib` for resources. Long-lived components follow the Lifecycle protocol.
- Time limits (`asyncio.timeout`) on every external call; the limit is a named constant or a config value.

### Architecture and layering

```
api/routes  ->  orchestration / managers  ->  repositories (storage)
                      |-> executors -> devices (WebSocket)
                      |-> llm (LLMRouter) / memory (MemoryManager) / security (SecurityManager)
```

- Routes validate input and return Pydantic models; no business logic, no SQL.
- Managers hold business logic; repositories hold queries; neither reaches "up".
- `device/` imports nothing from `pai`. `pai.plugins.{versioning,release,manifest_install}` stay free of heavy imports.
- All capability execution goes through `orchestrator.execute_action`; all memory writes through `MemoryGuard`; all model
  calls through `LLMRouter`. Do not add a second path.
- Dependencies are passed in (constructor or `app_context.py`), not imported as globals. No import cycles; if two modules need
  each other, extract the shared type to a third.
- Do not add an abstraction (base class, registry, plugin point, option) until there are two real callers.

### Formatting

`ruff format`, line length 120 (the width the code is written in), double quotes, trailing commas, isort-style imports
(`ruff check --select I`). New files are checked; legacy files are not reformatted unless you are rewriting them anyway.

---

## Dart (Flutter)

`frontend/`, checked by `flutter analyze` with `flutter_lints` (CI: `--no-fatal-infos`). Details in `frontend/AGENTS.md`.

- Types `UpperCamelCase`, members and variables `lowerCamelCase`, files and directories `lowercase_with_underscores`, constants
  `lowerCamelCase` (Dart style), private members `_prefix`.
- Typed models in `lib/models/` with `fromJson`/`toJson`; no raw `Map<String, dynamic>` or `dynamic` leaving the model/service
  layer. Use `enum` (with `fromWire`/`wire` helpers) for statuses and event types; do not compare wire strings in widgets.
- Doc comments (`///`) on public classes and methods; comments explain why.
- Services (`lib/services/`) talk to the API; widgets (`lib/ui/`) do not. No business logic in `build`.
- Tests under `frontend/test/` mirror `lib/`; goldens are regenerated on purpose (see `CLAUDE.md`).

## JavaScript (admin panel)

`src/pai/api/admin/static/js/`: plain ES modules, no new frameworks or build step, `camelCase` functions and variables,
`PascalCase` classes, `UPPER_SNAKE_CASE` constants, `const` by default, no globals, JSDoc on exported functions. Untrusted text is
inserted with `textContent`, never `innerHTML`. Pure logic lives in `*_model.js` files that `node --test` covers
(`tests/admin/js`). Scripts load from `'self'`; no CDN.

## Kotlin

`frontend/android/`: official Kotlin style, `PascalCase` types, `camelCase` members, `UPPER_SNAKE_CASE` constants. The native
plugin ABI is stable: change it only with the matching Dart and C++ sides and a version bump.

## Config, manifests and prompts

- **config.yaml / overrides.yaml:** every key matches a field in `src/pai/config/` (`pai-validate-config`). Add the field first.
  Secrets only in `.env`.
- **Plugin manifests:** `camelCase` keys as the schema defines; `manifest.schema.json` and `manifest_models.py` change together
  (`pai-validate-manifests plugin_registry/plugins`). A released plugin version is immutable: new version folder (`plugin_registry/AGENTS.md`).
- **Prompts:** never edit a released `.j2`; add a version, update `_meta.yaml` (`current`, `variables`, `versions`) and the tests
  that assert on prompt text (`prompts/AGENTS.md`). Variables are declared; templates use `StrictUndefined`.
- **SQL / migrations:** schema changes go through `storage/migrations.py` and work on SQLite and PostgreSQL.
- **Docker/compose/shell:** `set -euo pipefail` in new scripts, quote variables, no secrets in images or compose files.

---

## Testing

- pytest with `asyncio_mode = auto`. One test file per module, under the folder for its area (`tests/<area>/`).
- Name tests for the behaviour: `test_a_denied_step_is_not_replanned`. Arrange / act / assert, one reason to fail.
- Assert behaviour and results, not implementation details or log text. Use the real models, not hand-written dicts, as
  inputs so a contract change fails the test.
- Cover: the normal path, boundaries and empty input, validation failure, the error path you document, and (for security
  code) the attacker's input.
- Fakes over mocks where a fake exists (`tests/conftest.py`, per-area fixtures). Never contact the network, a real LLM or Docker
  in the default run; mark such tests `integration` or `live_llm`.
- Deterministic: wait on events (`await bus._event_queue.join()`), not `sleep`; no ordering dependence; clean up everything
  you start (see the "Things that bit before" list in `CLAUDE.md`).
- Do not delete, skip or weaken a test to make a change pass. Fix the code, or change the test with the reason in the PR.
- Test code is held to a lighter lint (no annotation, docstring, print or magic-number rules) but is still formatted and
  readable. Type-annotate helpers and fixtures when it helps.

---

## Tooling

| Tool | Where configured | Role |
|---|---|---|
| ruff (lint) | `[tool.ruff.lint]` in `pyproject.toml` | `E4 E7 E9 F B I UP T20 BLE S110 S112 ANN D100 PLR2004 RUF`; per-file ignores for tests, scripts and CLIs |
| ruff (format) | `[tool.ruff.format]`, line length 120 | formatter for new files; replaces black |
| mypy | `[tool.mypy]`, `strict = true`, `pydantic.mypy` plugin | static types for `src/pai` |
| `scripts/lint_ratchet.py` | `scripts/lint_baseline/*.json` | the ratchet and the new-file format check |
| `.githooks/pre-commit` | `git config core.hooksPath .githooks` | ruff ratchet on staged files, format of added files (seconds) |
| `.github/workflows/code-standards.yml` | | CI: `ruff` job (blocking once marked required), `mypy` job (advisory) |
| `.editorconfig` | repo root | charset, line endings, indentation for every language |
| pytest, flutter test, node --test | see `CLAUDE.md` | behaviour |
| flutter analyze | `frontend/analysis_options.yaml` | Dart lint |

Why ruff instead of black + flake8 + isort: one fast tool already covers formatting, imports and lint; `black` was pinned
but never used or enforced, so it was removed from the dev group. mypy was configured but missing from the dev dependencies; it
is now pinned.

Rules deliberately **not** enabled, and why: `D1xx` beyond module docstrings (class and function docstrings are judged in
review: a rule that demands one on every function produces filler), `E501` (the formatter owns line length; long strings are
allowed), `TRY003` (message-in-raise is fine here), `ANN401` and `B008` (see `pyproject.toml`), `ruff` security `S` rules apart
from swallowed errors (a separate review: `SECURITY` docs).

### Enabling a stricter rule later

Add the rule to `select`, run `scripts/lint_ratchet.py ruff --update --allow-growth` once in the same change so the baseline
records the starting point, and review the baseline diff. From then on the count can only fall.

---

## Validating compliance

```bash
uv sync --group dev                                   # ruff + mypy
git config core.hooksPath .githooks                   # once per clone

.venv/bin/python scripts/lint_ratchet.py ruff                      # no new lint findings (about 5 s)
.venv/bin/python scripts/lint_ratchet.py ruff --files path/to/a.py # just your files
.venv/bin/python scripts/lint_ratchet.py format-new --base origin/main   # new files are formatted
.venv/bin/python scripts/lint_ratchet.py mypy                      # no new strict-type findings (about 2.5 min)
.venv/bin/python -m ruff check path/to/file.py                     # full list for one file, legacy included
.venv/bin/python -m ruff format --diff path/to/new_file.py         # what the formatter would change
.venv/bin/python -m pytest tests/utils/test_lint_ratchet.py -q     # the ratchet's own tests
.venv/bin/python scripts/run_tests_parallel.py                     # the whole suite
cd frontend && flutter analyze && flutter test
python3 design_docs/validate.py                                    # design record
```

---

## Known gaps in the existing code

Measured on 2026-12-13, after the package-by-package cleanup of `src`, `device`, `scripts`, `tests` and the Flutter app
(behaviour unchanged on purpose). The ratchet keeps these from growing; they are the places to start when someone has time.

| Gap | Count | Notes |
|---|---|---|
| ruff findings in the baseline | 14 (`UP045` 12, `BLE001` 2) | the two `BLE001` are `except Exception` blocks in `security/manager.py` that fail OPEN (`_device_path_policy`, `confirmation_info`): decide the safe behaviour, then fix |
| mypy strict findings | 478 in 125 files (was 1,945 in 287) | top codes: `union-attr` 124, `arg-type` 80, `no-any-return` 51, `attr-defined` 44, `import-untyped` 32, `unreachable` 25; mostly an Optional used without a guard |
| `ruff format` | `src`, `device`, `scripts`, `tests` are formatted; 50 files in `plugin_registry/` are not | the CI gate still checks only NEW files, so formatted files can drift back |
| Plugin artifacts (`plugin_registry/plugins`) | not cleaned | a released version is immutable: any edit is a new plugin version |
| Flutter analyzer | 127 infos, 125 are `deprecated_member_use` | the `package:flutter/material.dart` to `material_ui` migration changes dependencies |
| `dict[str, Any]` across boundaries | about 38 | candidates for Pydantic models |
| Two logging systems | 115 modules use loguru, 91 use stdlib `logging` | converge on loguru |
| No central exception hierarchy | | exception classes live in their modules (the empty `pai/utils/errors.py` was deleted, CLAUDE.md corrected) |
| `pip install -e ".[dev]"` in `tests.yml` | | there is no `dev` extra (dev tools are a dependency group); pip ignores it with a warning (ISS-0274) |
| `[tool.black]` (100 cols) | removed | was configured, never run, and contradicted the code's width |
