# AGENTS.md: mandatory instructions for AI coding agents (PAI)

These rules apply to every AI coding agent (Claude Code, Codex, Cursor, Copilot, ...) and to human contributors. Read them
before writing, changing or reviewing code.

- **What PAI is, commands, architecture, per-feature rules:** `CLAUDE.md` (same rules for every agent, not only Claude).
- **Detailed conventions with examples, rationale and rollout:** `docs/developer_guides/coding_standards.md`.
- **Design record:** `design_docs/` (read `INDEX.md` and the module README before changing a module).
- **Scoped rules:** a nested `AGENTS.md` (`device/`, `frontend/`, `tests/`, `prompts/`, `plugin_registry/`) adds to this file
  and wins where it is more specific. If two files disagree, the closer one wins; if you cannot tell, ask.

## 1. The standard, in one paragraph

New and changed code is clean under the rules below. Old code is NOT cleaned up as a side effect: the repo predates these
rules, so existing violations are tolerated by a **ratchet** (section 9) that only lets the count go down. Do not refactor
unrelated code, do not reformat files you only touch, and never suppress a finding to make the checker pass.

## 2. Working rules

- Follow the existing architecture and boundaries (section 8). Look for an existing model, enum, constant or helper
  before writing one. Do not duplicate functionality.
- Make the smallest change that solves the task. No drive-by renames, reformatting or "while I was here" edits.
- No premature abstractions: do not add a base class, factory or option for one caller. Three similar lines beat a wrong
  abstraction. Remove dead code you create.
- Preserve backward compatibility (API fields, config keys, manifest schema) unless the task says otherwise.
- Never silently ignore an error. Never hardcode secrets, tokens, credentials or environment-specific values.
- If a request conflicts with these rules, say so before proceeding. If a rule cannot reasonably be followed, say why in
  the code or the PR.

**Design standards** (owner, 2026-12-23). They apply to new and changed code; the ratchet rule of section 1 still holds.

1. **Modularity, separation of concerns.** One module, one responsibility. Domain rules stay pure (no I/O, no framework);
   storage, network and UI sit at the edges; routes and widgets hold no business logic.
2. **SOLID.** Depend on a small `Protocol`, passed in through the constructor. Extend through the existing seams (executor,
   planning strategy, provider, `BuiltinPlugin`), not with another branch in a large class.
3. **DRY and KISS.** One place for each rule or fact, and the simplest code that is correct. Similar lines that change for
   different reasons are not duplication.
4. **Patterns and standard solutions.** Use the known pattern, algorithm, protocol or maintained library before inventing
   one; name the pattern only when it helps the reader.
5. **Testable, extensible, consistent.** A component can be tested without the whole app. Follow the names, interfaces and
   layout of its neighbours.
6. **No overengineering.** An abstraction needs a second real use, or a boundary to protect.

`orchestrator.py`, `goal_decomposer.py`, `tasks/manager.py` and `app_context.py` are already too large: put new behaviour in
its own module and leave only the call there.

## 3. Python (backend `src/pai`, device agent `device/src`, `scripts`, `tests`)

Target Python 3.12. Every item applies to new and changed code.

**Naming.** Modules/packages `snake_case`; classes `PascalCase`; functions, methods, variables `snake_case`; constants
`UPPER_SNAKE_CASE`; non-public names start with one `_`. Names say what the thing is (`device_id`, not `d`; no `data`,
`obj`, `tmp`, `manager1`). Booleans read as questions (`is_online`, `has_grant`). Exceptions end in `Error`. Test files
`test_<module>.py`, test functions `test_<behaviour_as_a_sentence>`.

**Types.** Annotate every parameter and return value (including `-> None`, `__init__`, async functions, nested functions
that escape). Use built-in generics and unions (`list[str]`, `dict[str, int]`, `X | None`), never `typing.List/Dict/Optional`.
`Any` needs a one-line reason; prefer `object`, a `Protocol`, a `TypeVar` or a model. Use `Protocol` or an ABC for a
component contract. The target is `mypy --strict` (configured in `pyproject.toml`).
FastAPI: a route's return annotation becomes its `response_model` when the decorator has none. On a `status_code=204` route
write `-> None` with `response_model=None` (any other annotation makes the module fail to import); for a plain dict or a
`Response` return set `response_model=None` too, or the annotation starts validating and filtering the body.

**Data contracts.** Anything that crosses a module, process or network boundary is a **Pydantic v2 model**, not a `dict`:
API requests/responses, config, events, messages, task and plan specs, tool results, WS frames. Give fields real types and
constraints (`Field(ge=1)`, `Literal`, enums, `model_validator`). Reuse the model in `src/pai/models/`, `planning/models.py`,
`config/` and the module's own `models.py` before creating a new one. A plain `dict[str, Any]` is acceptable only for data
that is genuinely free-form and untrusted (a plugin's arbitrary JSON, a provider's raw payload), at the edge, and is
validated into a model as soon as it enters PAI code. Prefer `frozen=True` for models that are values (events, specs, results); leave it off when the object is updated in place. Use
`dataclass` only for internal value holders that never serialize.

**Enums.** A fixed set of states, kinds, modes, event names or operation names is a `StrEnum` (`pai/common/enums/`
holds the shared ones: `TaskType`, device, LLM, permission, plugin enums; a module-private enum lives in that module).
Compare with the member, never the literal (`status is TaskStatus.RUNNING`, not `status == "running"`). Event/frame
`type` strings that travel over the WebSocket, the event bus or SSE are enum members too; the wire value stays the same.
Do NOT make an enum for a genuinely open set (user text, plugin ids, capability ids chosen by manifests).

**Constants and magic numbers.** A literal used in more than one place, or whose meaning is not obvious, is a named
constant: module-level `UPPER_SNAKE_CASE` with a unit in the name or a comment (`REQUEST_TIMEOUT_SECONDS = 30`), or, when
an operator should be able to change it, a field in `src/pai/config/` (every key must match the Pydantic config).
Shared constants go in `pai/common/constants.py` or the owning module; do not scatter the same literal across files.
`0`, `1`, `""`, HTTP 200/404 written as `status.HTTP_404_NOT_FOUND`, and indexes in obvious slicing are fine.

**Docstrings.** Every module has a docstring saying what it is responsible for (and what it is not). Every class has one.
Every public function/method has one, unless its name and types say everything. Style: a one-line summary in the
imperative or noun phrase, then, only when they add information, `Args`, `Returns`, `Raises` and side effects. Do not
restate the signature. Private helpers get one only when the behaviour is not obvious.

**Comments.** Explain WHY: a non-obvious constraint, a security reason, an ordering requirement, a workaround (with the
issue/ISS id), a design choice and the alternative you rejected. Never narrate WHAT the next line does. No commented-out
code, no TODO without an owner or an ISS/TODO.md reference.

**Logging.** Use loguru: `from loguru import logger` (the project's logging; `observability/logging.py` configures it).
Never `print()` in `src` or `device/src` except in command-line entry points (`cli*.py`, `pai_update`) whose job is
stdout. Log with placeholders and context (`logger.warning("device {} dropped: {}", device_id, reason)`), at the right
level (DEBUG detail, INFO lifecycle, WARNING recoverable, ERROR a failed operation, `logger.exception` inside `except`).
Never log secrets, tokens, passwords, memory contents, prompts, tool output or file contents. New modules must not add
stdlib `logging`.

**Errors.** Raise the most specific exception that exists; define a small domain exception in the owning module (a
subclass of a specific base, not `Exception` itself) when callers need to tell it apart. `raise NewError(...) from err`
when translating. Catch specific exceptions. A broad `except Exception` is allowed only at a real boundary (request
handler, task runner, WebSocket loop, background task, plugin call) and must log with context and either re-raise,
convert to a typed failure, or return a defined fallback; never `except: pass`. Expected failures (missing item, denied
permission) are explicit return values or typed exceptions, not control flow by exception. Messages say what failed and
what the caller can do; they never contain secrets.

**Async.** Do not block the event loop (no `time.sleep`, sync network or file IO on hot paths; use `asyncio.to_thread`).
Keep a reference to every `asyncio.create_task`, and cancel and await it in `shutdown()`. Long-lived components implement
the Lifecycle protocol (`initialize` / `shutdown` / `is_initialized`).

**Imports and layout.** Absolute imports, sorted by ruff (`I`). No wildcard imports, no import cycles, no import-time side
effects (no network, file or DB access when a module is imported). Keep `pai/__init__` lazy.

## 4. Other languages

- **Dart/Flutter (`frontend/`):** `flutter_lints`; `lowerCamelCase` members, `UpperCamelCase` types, `lowercase_with_underscores`
  files; typed models in `lib/models/`, no `dynamic` or raw `Map<String, dynamic>` outside `fromJson`/`toJson`; see
  `frontend/AGENTS.md`.
- **JavaScript (admin panel `src/pai/api/admin/static/js/`):** plain ES modules, no new frameworks, `camelCase`, `const` by
  default, tests under `tests/admin/js` (`node --test`); never `innerHTML` with untrusted text.
- **Kotlin (`frontend/android/`):** official Kotlin style; keep the plugin ABI stable.
- **YAML/JSON/manifests:** 2-space indent; config keys must exist in `src/pai/config/`; plugin manifests validate against
  `manifest.schema.json`.
- **Jinja prompts:** versioned files only (see `prompts/AGENTS.md`).

## 5. Architecture boundaries (do not cross)

- `device/` imports NOTHING from `pai` (it speaks only the public API). The backend never imports a plugin artifact.
- API route -> orchestrator/manager -> repository. Routes validate and return Pydantic models; they hold no business logic and
  no SQL. Repositories hold SQL; managers do not build queries.
- Every capability call, from chat, schedules or agents, goes through `orchestrator.execute_action` (authorization,
  confirmation and audit). Never call an executor or device directly to skip a gate.
- Memory is written only by `MemoryManager` through `MemoryGuard`. LLM calls go through `LLMRouter` (usage limits and
  cost tracking); model, tool or web text is untrusted data and goes through `PromptGuard` / `StreamingSanitizer`.
- `requires_confirmation` is never read from LLM output. Never approve a confirmation yourself in a test or script.
- Configuration comes from `config/` and `.env` (secrets), never from literals; new keys are added to the Pydantic config.

## 6. Testing

- Every behaviour change or fix has a test that fails without it. Cover the normal case, edge cases and the failure path;
  test validation and error handling, not only the happy path.
- Use the existing fixtures (`tests/conftest.py`, in-memory SQLite `session_factory`); never `import conftest`. No real
  network, LLM or Docker in the default run: mock, or mark it (`integration`, `live_llm`).
- Never weaken, skip, delete or loosen an assertion to get a change through. A failing test is information: fix the code or,
  if the test is wrong, explain why in the PR.
- Tests are deterministic: no sleeps used for ordering (wait on an event or queue), no dependence on test order, clean up
  every resource. Memory-growth tests live in `tests/leaks` and run alone.
- Typed test helpers are welcome; annotations are not required on test functions (ruff skips them under `tests/`).

## 7. Documentation and the design record

Every feature or bugfix ends with the design record updated in the same branch (see `CLAUDE.md`, "Design documentation"),
then `python3 design_docs/validate.py`. User-visible behaviour also updates `docs/`. Update the nearest README when a
module's behaviour or interface changes. Commit messages are Conventional Commits (`scripts/check_commit_msg.py`).

## 8. Tools and how they are enforced

| Concern | Tool | Command | Enforcement |
|---|---|---|---|
| Lint (bugs, imports, typing syntax, prints, swallowed errors, annotations, module docstrings, magic numbers) | ruff | `.venv/bin/python scripts/lint_ratchet.py ruff` | ratchet: pre-commit hook + CI `ruff` |
| Format | ruff format | `.venv/bin/python -m ruff format <file>` | new files only: pre-commit + CI |
| Static types | mypy (`strict`) | `.venv/bin/python scripts/lint_ratchet.py mypy` (about 2.5 min) | ratchet, CI `mypy` (advisory for now) |
| Python tests | pytest | `.venv/bin/python scripts/run_tests_parallel.py` | CI `tests` |
| Dart | flutter analyze / test | `cd frontend && flutter analyze && flutter test` | CI `tests` |

One-time setup per clone: `uv sync --group dev` and `git config core.hooksPath .githooks`.

## 9. The ratchet: how existing violations are handled

`scripts/lint_baseline/{ruff,mypy}.json` count the findings that already exist, per file and rule. A check fails only when a
(file, rule) pair has MORE findings than its baseline, so a new file must be completely clean and a touched legacy file
must not get worse. You may fix legacy findings in code you are already changing; then run
`scripts/lint_ratchet.py <tool> --update` to lock the improvement in. `--update` refuses to record a rise. Do not use
`--allow-growth`, `# noqa`, `# type: ignore` or per-file ignores to hide a new finding; if a rule is wrong for a place,
fix the config with a comment saying why, in its own reviewed change. A suppression needs a specific code and a reason on
the same line.

## 10. Before you say you are done

1. Re-read your diff: right layer, no duplicated logic, no stray debug code, no unrelated edits.
2. `.venv/bin/python scripts/lint_ratchet.py ruff --files <changed .py files>` and `format-new --staged` pass.
3. Run the tests for the area you touched (commands are in `CLAUDE.md`), and the wider suite for cross-cutting changes.
4. Design record and docs updated; `python3 design_docs/validate.py` passes.
5. Report honestly: what you ran, what failed, what you could not run, and any existing violation you noticed but left.

**These rules are mandatory for all new code, modifications, refactoring and reviews.**
