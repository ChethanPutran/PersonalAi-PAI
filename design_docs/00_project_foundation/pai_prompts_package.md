# pai-prompts: the prompt registry as a standalone package

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FND-009 |
| Title | pai-prompts: versioned Jinja2 prompt registry and the generic prompt shrinker as an installable package that imports nothing from PAI |
| Module | [00 Project foundation](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `packages/pai-prompts/tests`, `tests/prompts` and the directories that use the registry) |
| Created / Updated | 2026-12-22 / 2026-12-22 |
| Version | 1.0 |
| Related | [prompt_registry_and_versions.md](prompt_registry_and_versions.md) (PAI-FND-002), [configuration_system.md](configuration_system.md) (PAI-FND-001), [pai_trace_package.md](../07_observability/pai_trace_package.md) (PAI-OBS-011, the same pattern) |
| Implementation references | `packages/pai-prompts/` (`pyproject.toml`, `README.md`, `src/pai_prompts/{__init__,config,registry,shrink}.py`, `tests/`), `src/pai/prompts/registry.py` (re-export), `src/pai/prompts/shrink.py` (PAI's steps), `src/pai/prompts/tracker.py`, `src/pai/config/models/prompts.py` |

## 2. Problem Statement

The prompt registry (versioned Jinja2 templates, `_meta.yaml`, strict variables, frozen cache) is generic and the owner wants it
in other projects. It lived in `src/pai/prompts/` and read its settings model from `pai.config`; the prompt shrinker mixed a
generic engine with PAI's own cutting steps and PAI's token estimate.

## 3. Goals and Non-Goals

### Goals
- One installable package, `pai-prompts` (import name `pai_prompts`), depending only on `jinja2`, `pyyaml` and `pydantic`.
- PAI behaves exactly as before: same template resolution, same errors, same warnings, same shrink cuts (byte-identical).
- PAI-specific parts (database tracker, the planner and reply shrink steps, the token estimate) stay in PAI.

### Non-Goals
- Publishing to PyPI (installs from the repository path or git, see the package README).
- Moving the template files: they stay in the repository's `prompts/` folder.
- Moving `PromptGuard` or `PromptsConfig` / `PromptsGuardConfig` (security, PAI-only).

## 4. Current Implementation

### 4.1 What moved
| From | To | Notes |
|---|---|---|
| `src/pai/prompts/registry.py` (`git mv`) | `pai_prompts/registry.py` | `PromptRegistry`, `PromptTemplate`; logic unchanged. New public `load_meta()` (old `_load_meta` kept as an alias) and `undeclared_variables(id, version=None, *, ignore={"loop"})` |
| `PromptRegistryConfig` in `src/pai/config/models/prompts.py` | `pai_prompts/config.py` | re-exported from `pai.config.models.prompts`: same class, config schema and `pai-validate-config` unchanged |
| engine and text helpers of `src/pai/prompts/shrink.py` | `pai_prompts/shrink.py` | `shrink(..., estimate=)`, `Cut`, `ShrinkResult`, `State`, `Step`, `cuts_summary`, `shorten_lines`, `keep_last_lines`, `cut_block`, `first_sentence`, default `estimate_tokens` (4 characters per token) |

### 4.2 Public API (`pai_prompts`)
- `PromptRegistryConfig(root="./prompts", frozen=True, override_versions={})`.
- `PromptRegistry(config)`: `get(id, version=None) -> PromptTemplate`, `list_versions(id)`, `current_version(id)`,
  `load_meta(id)`, `undeclared_variables(id, version=None, *, ignore=JINJA_BUILTINS)`.
- `PromptTemplate`: `id`, `version`, `source`, `sha256` (12 hex), `meta` (the version's entry), `render(**vars)` (missing
  variable = `ValueError`).
- `pai_prompts.shrink`: see 4.1.
- `pai_prompts/__init__` imports only the config eagerly; `PromptRegistry` / `PromptTemplate` load lazily (PEP 562), so the
  light tooling jobs that run `pai-validate-config` without Jinja2 still work.

### 4.3 PAI side
- PAI code imports `pai_prompts.*` directly (`app_context`, `planner`, `goal_decomposer`, `orchestrator`, `tracker`).
- `src/pai/prompts/registry.py` is kept as a re-export: `pai.prompts.registry.PromptRegistry` is the documented path
  (CLAUDE.md) and about 50 test modules import it.
- `src/pai/prompts/shrink.py` keeps PAI's steps (`planner_steps`, `reply_steps`, their character limits) and a `shrink`
  that runs the package engine with `pai.llm.breakdown.estimate_tokens`, so PAI's estimate stays the one source.
- `src/pai/prompts/tracker.py` (`PromptVersionTracker`, `prompt_renders` table) stays: it needs PAI's database models.
- `GoalDecomposer.initialize()` and `PlanCritic.check_prompt()` call `undeclared_variables` instead of their own regex
  (same pattern; the plan critic passes `ignore=frozenset()`, as it never exempted `loop`).
- The registry does not trace and uses stdlib `logging` (bridged to loguru by PAI's logging setup), so it needs no
  `pai-trace`.

### 4.4 Build and tooling
uv workspace member, backend dependency `pai-prompts`, `uv.lock`; pytest `pythonpath`; CI installs
`./packages/pai-prompts` wherever it installs the backend (tests incl. cache key, code-standards, versions,
plugin-manifests, release-plugin); `docker/Dockerfile.backend`; ruff, format-new, mypy and bandit cover it;
`scripts/run_tests_parallel.py` runs `packages/pai-prompts/tests`.

## 8. Implementation Status

Implemented on branch `refactor/pai-prompts-package`.

## 9. Testing and Validation

- `.venv/bin/python -m pytest packages/pai-prompts/tests -q`: no module imports `pai` / `pai_device` / `pai_update` (AST
  check and a clean subprocess import); the config imports with Jinja2 blocked; render, version choice (argument, override,
  `current`), `StrictUndefined` error, undeclared version and missing files, meta without `current`,
  `undeclared_variables`, frozen cache ignoring edits, dev mode reloading and warning without a version bump; shrink engine
  order/stop/skip, custom estimator, text helpers.
- `tests/prompts` (97, unchanged) and the directories that use the registry or the shrinker (planning, chat, agent, admin,
  orchestration, memory, llm, config).

## 10. Known Limitations and Future Work

- `undeclared_variables` is a regex over `{{ name`: a loop variable printed as `{{ x }}` is reported as undeclared (as the
  old check did). A Jinja AST check (`jinja2.meta.find_undeclared_variables`) would be exact but would change what PAI's
  startup accepts, so it was not done here.
- The registry logs through stdlib `logging` with `%`-formatting; it is not a loguru user like the rest of PAI.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-22 | 1.0 | Initial document | Owner wants the prompt registry in other projects |

## 12. References

`packages/pai-prompts/README.md`, [prompt_registry_and_versions.md](prompt_registry_and_versions.md), `packages/pai-trace/`
(the first package extracted the same way).
