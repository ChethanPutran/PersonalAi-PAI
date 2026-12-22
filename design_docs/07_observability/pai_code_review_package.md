# pai-code-review: the code review engine as a standalone package

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-013 |
| Title | pai-code-review: the code review engine and its terminal command as an installable package that imports nothing from PAI |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `packages/pai-code-review/tests`, `tests/code_review`, `tests/admin/js/code_review_model.test.mjs`) |
| Created / Updated | 2026-12-22 / 2026-12-22 |
| Version | 1.0 |
| Related | [code_review.md](code_review.md) (PAI-OBS-008, what the engine does), [pai_trace_package.md](pai_trace_package.md) (PAI-OBS-011, the same split for tracing), [admin_ai_assistant.md](admin_ai_assistant.md) (PAI-OBS-005, the optional verifier) |
| Implementation references | `packages/pai-code-review/` (`pyproject.toml`, `README.md`, `src/pai_code_review/`, `tests/`), `src/pai/code_review/service.py`, `src/pai/api/routes/dev_code_review.py` |

## 2. Problem Statement

The code review engine (PAI-OBS-008) was written to review any repository, and its modules already imported nothing from the
PAI runtime, but it lived inside `src/pai/code_review/`, so using it on another project meant installing the whole backend.
The owner wants it as its own package, like `pai-trace`.

## 3. Goals and Non-Goals

### Goals
- One installable package, `pai-code-review` (import name `pai_code_review`), with no dependencies at all (standard library
  only), that installs the `pai-code-review` terminal command.
- PAI keeps behaving exactly as before: same admin tab, same routes and dev-tools gate, same run folders, same CLI.
- What needs PAI (the router-backed model, usage attribution, one-run-at-a-time service, routes) stays in PAI.

### Non-Goals
- Publishing to PyPI (it installs from the repository path or git, see the package README).
- Packaging the admin tab (`views/code_review.js`, `code_review_model.js`).
- Changing how the review works (prompts, limits, report format).

## 4. Current Implementation

### 4.1 What moved (`git mv`, history kept)
`__init__`, `models`, `files`, `chunker`, `parse`, `prompts`, `checks`, `llm`, `store`, `report`, `verify`, `engine`, `cli`
from `src/pai/code_review/` to `packages/pai-code-review/src/pai_code_review/`; `tests/code_review/test_code_review_core.py`
(engine-only, no `pai` import) became `packages/pai-code-review/tests/test_engine.py`.

### 4.2 Public API
`pai_code_review`: `ReviewEngine`, `RunStore`, `ReviewConfig`, `parse_config`, `Finding`, `Progress`, `ReviewError`, `LLM`
(protocol: `async complete(system, user, *, max_tokens) -> str`), `HttpLLM`, `LLMError`. Submodules used by PAI and other
callers: `files.discover|resolve_root|read_text`, `store.list_runs|new_run_id|valid_run_id`,
`verify.Verifier|DirectVerifier|AdminAIVerifier|RepoView`, `checks.dedupe`, `models.severity_rank`, `cli.main`.

### 4.3 Changes made in the move
| Change | Why |
|---|---|
| `HttpLLM` and the CLI's model-list call go through `llm.open_http` (an `OpenerDirector` with http(s) handlers only, plus proxy, redirect and error handling) instead of `urllib.request.urlopen` | `urlopen` also opens `file:`, `ftp:` and `data:` URLs, including through a redirect; `require_http_url` only checked the first URL. It also clears the two baselined bandit B310 findings instead of carrying them to new paths |
| The import guard test checks that importing the package loads nothing from `pai`, `pai_device` or `pai_update` (it used to check only a few PAI runtime packages) | The package must work without PAI |
| `test_code_review_standalone.py`: AST check (no `pai` import, standard library only) and a clean subprocess import of every module; `--help` through the console-script function | Same guard as `pai-trace`, plus the "no dependencies" promise |

The CLI still reads `REVIEW_LLM_URL`, `REVIEW_LLM_MODEL`, `REVIEW_LLM_API_KEY` and, as before, falls back to
`LLM_PROVIDERS__LOCAL__API_KEY` for the key (kept for compatibility; documented in the package README).

### 4.4 PAI side
- `src/pai/code_review/service.py` (`ReviewService`, `RouterLLM`, `allowed_roots_from_env`) imports the engine from
  `pai_code_review.*`; `RouterLLM` uses `pai.llm`, and the service sets `pai.llm.cost.current_user` for the run.
  `src/pai/code_review/__init__.py` is a docstring only (no forwarding modules).
- `src/pai/api/routes/dev_code_review.py` imports `ReviewError` from `pai_code_review.models`; the dev-tools gate is unchanged.
- The `pai-code-review` console script moved from the root `pyproject.toml` to the package's `[project.scripts]`; it is still
  installed in PAI's environment because PAI depends on the package.

### 4.5 Build and tooling
uv workspace member (`[tool.uv.workspace]`, `[tool.uv.sources]`), backend dependency `pai-code-review`, `uv.lock`; pytest
`pythonpath` and ruff `known-first-party`; CI installs `./packages/pai-code-review` wherever it installs the backend (tests,
code-standards, versions, plugin-manifests, release-plugin) and the tests cache key includes its `pyproject.toml`;
`docker/Dockerfile.backend` copies it; ruff, format-new, mypy and bandit cover it; `scripts/run_tests_parallel.py` runs
`packages/pai-code-review/tests`.

## 8. Implementation Status

Implemented on branch `refactor/pai-code-review-package`.

## 9. Testing and Validation

- `.venv/bin/python -m pytest packages/pai-code-review/tests -q`: the engine tests that were `tests/code_review/test_code_review_core.py`
  (discovery, chunker, parser, quote check, resume, stop, deadline, circuit breaker, verifiers, `HttpLLM` against a local fake
  server, the CLI end to end) plus the standalone guard.
- `.venv/bin/python -m pytest tests/code_review -q`: the routes and service inside PAI (dev-only gate, admin only, start / stop /
  resume / report, path confinement).
- `node --test tests/admin/js/code_review_model.test.mjs`.

## 10. Known Limitations and Future Work

- The CLI's key fallback to `LLM_PROVIDERS__LOCAL__API_KEY` is a PAI name inside the package; harmless elsewhere (unset = no key).
- The admin tab is not packaged.
- Admin AI's `read_source` / `search_code` allow-list (`pai.admin_ai.source.SOURCE_DIRS`) does not include `packages/`, so the
  assistant can no longer read the engine's source (nor `pai_trace`'s). Tracked as ISS-0402.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-22 | 1.0 | Initial document | Owner wants the code review engine in other projects |

## 12. References

`packages/pai-code-review/README.md`, `src/pai/code_review/README.md`, [pai_trace_package.md](pai_trace_package.md) (the first
package split, same layout).
