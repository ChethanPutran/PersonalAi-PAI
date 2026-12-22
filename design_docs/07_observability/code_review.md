# Code Review (overnight review of a codebase with the local model)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-008 |
| Title | Code Review: a resumable, model-driven review of a whole codebase, started from the admin panel or a terminal |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `packages/pai-code-review/tests`, `tests/code_review` and `tests/admin/js/code_review_model.test.mjs`; a live run with the local Qwen3-32B model on a small file, section 8). Not yet run over the whole codebase. |
| Owner | PAI maintainers |
| Created / Updated | 2026-12-11 / 2026-12-22 |
| Version | 1.3 |
| Related Documents | [admin_ai_assistant.md](admin_ai_assistant.md) (PAI-OBS-005, the optional verifier), [admin_plugin_lab.md](../02_plugin_system/admin_plugin_lab.md) (PAI-PLG-014, the dev-only gate this copies), [token_budget_and_context_guard.md](../10_llm_and_voice/token_budget_and_context_guard.md) (PAI-LLM-009, the context window the chunk size respects) |
| Related ADRs | none |
| Implementation References | `packages/pai-code-review/src/pai_code_review/` (the standalone `pai-code-review` package, PAI-OBS-013: `models, files, chunker, parse, prompts, checks, llm, store, engine, verify, report, cli`, standard library only, no `pai` import), `src/pai/code_review/service.py` (binds the run to the server), `src/pai/api/routes/dev_code_review.py` (`/system/dev/code-review/*`), `api/admin/static/js/views/code_review.js`, CLI `pai-code-review` (`packages/pai-code-review/pyproject.toml` script) |

## 2. Problem Statement

- A person with a local model wants to leave it reviewing a whole codebase overnight and read a ranked list of real bugs and
  improvements in the morning. PAI's code is about 77k lines of Python; a person cannot review it by asking questions.
- Today the admin **Ask AI** answers one question per turn (at most 12 tool calls and 180 s), saves nothing and needs the browser
  open. It cannot work through hundreds of files.
- A local 32B model reading one chunk at a time produces many false findings and misses bugs that span files. A run is only useful
  if every finding is checked against the real code and callers before a person sees it.
- The tool must not be a PAI-only script: the same module has to review **someone else's complex codebase** later, with its own
  rules and folders, without edits to PAI.

## 3. Goals and Non-Goals

### Goals
- Review every readable source file of a configured root in model-sized chunks, resumable after a crash, a restart, a stop or a
  deadline, and bounded in time, files, memory and model calls.
- Check each finding before it is shown: the quoted code must exist at the cited place, then a second pass reads the whole
  enclosing function and its callers/tests and answers yes / no / unsure with a failing input.
- A readable report (Markdown + JSON) grouped by area and severity, and a "copy as `ISSUES.md` rows" export.
- Reusable: root, folders, include/exclude globs, the project's own rules and the model are inputs, not constants. The engine knows no PAI
  names; PAI-specific wiring is only in `service.py` and the route.
- Start/stop/resume/watch from the admin panel, and the same engine from a terminal, on **development servers only**.

### Non-Goals
- It never edits, formats, commits or runs the reviewed code or its tests; findings are text for a person.
- It does not replace tests, linters or human review; its output is a ranked list of leads.
- No cloud model by default: the model is whatever route the admin configured (a local model keeps the code on the machine).
- Not available in production, to non-admins, from chat, schedules or agents.
- No automatic issue or PR creation.

## 4. Current Implementation

- `admin_ai` (PAI-OBS-005): a ReAct assistant with read-only `search_code`, `read_source` and (PR #236) `list_files`, `file_outline`,
  `read_symbol`, `find_references`, `tests_for`, over a fixed allow-list of PAI folders; one question per request, nothing persisted.
- Plugin Lab (PAI-PLG-014): the pattern for a dev-only admin tool: routes answer 404 unless `app.environment == development` and
  `admin.dev_tools`; long runs are background tasks polled by the tab, state in `admin.history_dir`.
- `LLMRouter` + `llm_routes.admin_ai` choose the model; every call is attributed to the calling admin (`CostTracker.current_user`);
  `PromptGuard` and `escape_boundaries` exist for untrusted text.
- There is **no** batch review anywhere.

## 5. Proposed Design

### Components

```
admin tab "Code Review" ──poll──┐        terminal: pai-code-review run|resume|report
                                ▼                       │
   /system/dev/code-review/*  (dev gate + admin)        │
                                ▼                       ▼
                       service.ReviewService  ── one run at a time, owns the asyncio task, audit, usage attribution
                                ▼
 engine.ReviewEngine:  files.discover → chunker.split → [review LLM call] → parse → quote check → dedupe
                                              → verify (Verifier) → store (JSONL) → report
        LLM protocol:      async complete(system, user, *, max_tokens) -> str      (service passes the LLMRouter route)
        Verifier protocol: async verify(finding, repo) -> Verdict
              DirectVerifier   gathers the enclosing function + references itself and asks the model (works on any repo)
              AdminAIVerifier  hands the finding to AdminAssistant.ask in process (reads across files with its tools; PAI repo only)
              none             findings stay "pending"
```

- **`files`**: walks the root, never follows a symlink out of it, applies include/exclude globs (defaults skip VCS, virtualenvs,
  build output, minified/generated code, migrations, `.env*`, keys, anything named secret/credential), skips binary files and
  files over `max_file_bytes`, stops at `max_files`. Returns relative POSIX paths only.
- **`chunker`**: Python is split on `ast` boundaries (decorators included; an oversized class is split per method; an oversized
  function by lines); every other language is split at blank lines near the size limit; a file that does not parse falls back to lines.
  A chunk carries the file's imports as marked context. `chunk.id` = path + line range + hash of the code, so an unchanged chunk is
  never reviewed twice and an edited one is.
- **`prompts`**: a fixed rubric (bug, security, robustness, performance, improvement, test-gap; severity; at most N findings; only what is
  visible in the code shown; quote one to three exact lines), the user's `rules` and the code, both wrapped in boundary markers
  and declared DATA. The model replies with a JSON object `{"findings": [...]}`.
- **`parse`**: tolerant of fences, prose around the JSON, trailing commas and truncated output (salvages complete findings); unknown
  categories/severities are normalised; line numbers are clamped into the chunk.
- **Quote check**: a finding whose `quote` (whitespace-normalised) does not occur in the file near the cited line is dropped and counted
  (`dropped_unquoted`). This removes most invented findings before any second model call.
- **Dedupe**: same file, nearby line and similar claim collapse into one (the higher severity wins).
- **`store`**: one folder per run under `<admin.history_dir>/code_review/<run_id>/`: `config.json`, `state.json` (progress, atomic
  write), `chunks.jsonl` (done chunks), `findings.jsonl`, `verdicts.jsonl`, `report.md`, `report.json`. Append-only JSONL, one
  `fsync`ed line per result; a torn last line is ignored on load; the schema version is stored.
- **`report`**: findings with verdict `yes` first, `unsure` separately, `no` and dropped counted not listed; grouped by top folder, sorted by
  severity; the exact failing input and the model's reason shown; an `ISSUES.md`-row export. All model text is escaped for HTML use.

### Data Models and Contracts
- `ReviewConfig` (root, paths, include, exclude, rules, verify, categories, max_files, max_file_bytes, chunk_chars, workers, max_hours,
  max_consecutive_failures, min_severity), `Chunk`, `Finding` (id, path, line, severity, category, claim, quote, why, suggestion, source,
  verdict, verdict_reason, failing_input), `Progress` (state, counts, eta, current file, error, llm_calls). See `models.py`.
- Routes (all `404` unless dev tools are on, then admin only): `POST /runs` (config), `GET /runs`, `GET /runs/{id}` (progress +
  top findings), `GET /runs/{id}/findings?verdict=&severity=&path=`, `POST /runs/{id}/stop`, `POST /runs/{id}/resume`,
  `GET /runs/{id}/report?format=md|json|issues`, `DELETE /runs/{id}`.

### Execution Flow
1. Validate the config (root exists and is a directory, paths stay inside it, numbers clamped), refuse if a run is active.
2. Discover files, build chunks, write `config.json`, set `chunks_total`.
3. A semaphore of `workers` runs review calls; each result is parsed, quote-checked, deduped and appended before the next is taken.
   Chunks already in `chunks.jsonl` are skipped (`chunks_skipped`), which is how resume works.
4. After review (or interleaved per file) each kept finding goes to the verifier; verdicts are appended.
5. The report is written when the run ends in any state, so a stopped run already has a usable report.
6. `stop` sets a flag checked between calls (in-flight calls finish or are cancelled at a short grace); `max_hours` sets the same flag.

### Error Handling
| Failure | Behaviour |
|---|---|
| One model call fails or times out | retry with jittered backoff (3 tries), then the chunk is recorded as failed and the run continues |
| `max_consecutive_failures` calls in a row fail | the run stops as `failed` with the last error (the model server is down), progress kept, resumable |
| Model returns prose / broken JSON | salvage complete findings; if none and the reply is long, retry once with a "JSON only" reminder |
| Model output is too long | `max_tokens` bound; a truncated JSON is salvaged up to the last complete finding |
| Server restarts (dev `--reload`) | the task dies; files are intact; the tab shows `stopped` and **Resume** continues from the first chunk not in `chunks.jsonl` |
| A file is unreadable / not UTF-8 / does not parse | read with replacement; fall back to line chunking; never fails the run |
| Disk write fails | the run stops as `failed` (never continues without saving) |
| Usage limit reached | counted as a failed call; the circuit breaker stops the run with the plain message |

### Security and Reliability
- **Dev-only**: `require_dev_tools` (404 outside a development server with `admin.dev_tools`) plus `get_current_admin`, the same dependency
  list as the Plugin Lab; the tab is hidden unless `dev_tools_enabled`, but the server is the enforcement.
- **Root confinement**: every path is resolved and must stay inside the configured root after symlink resolution; `..` and absolute paths are
  refused; the root itself is limited to the repository PAI runs from plus the folders in the `PAI_CODE_REVIEW_ROOTS` environment variable (no config key).
- **Secrets**: secret-looking files are excluded; secret-looking values are masked in code before it reaches any model; the report masks again.
- **Untrusted text**: code (comments, strings, docstrings) is DATA inside boundary markers; boundary tokens inside it are escaped; model output
  is never executed, never used as a path without validation, and the UI renders it with `textContent`.
- **Never writes to the reviewed repo**; reports live under `admin.history_dir`.
- **Bounded**: files, file size, chunk size, findings per chunk, findings kept per run (5000), workers (<= 8), one active run, report size.
- **Usage and audit**: calls run as the starting admin (`current_user`), so per-account limits and the cost ledger apply; start, stop, resume and
  delete are audited.

## 6. Design Alternatives

| Option | Decision |
|---|---|
| Ask AI once per file | Rejected: 12 calls / 180 s per turn, no persistence, the browser must stay open. Kept as the optional verifier. |
| One huge prompt per module | Rejected: a 32K window; quality drops with length; a failure loses everything. |
| Embedding retrieval for cross-file context | Deferred: the verifier gathers the enclosing symbol and references with exact search, which is cheaper and checkable. |
| A standalone script only | Rejected as the only form: no live progress, no stop/resume from the panel. The engine stays free of PAI runtime imports so a terminal wrapper reuses it. |
| Static analysers (ruff, bandit, mypy) | Complementary, not a replacement: they find different classes of problems; a later step can feed their output in as findings. |
| A cloud model | Not the default: the code would leave the machine; the route is configurable if the admin chooses it. |

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Data models and config parsing | Done | `code_review/models.py` |
| 2 | File discovery with root confinement and defaults | Done | `files.py` |
| 3 | Chunker (ast for Python, blank-line / size for others) | Done | `chunker.py` |
| 4 | Prompts, tolerant parser, quote check, dedupe | Done | `prompts.py`, `parse.py`, `checks.py` |
| 5 | Store (JSONL, atomic state) and report | Done | `store.py`, `report.py` |
| 6 | Engine: workers, retry, circuit breaker, stop, deadline, resume | Done | `engine.py` |
| 7 | Verifiers: direct, Admin AI, none | Done | `verify.py` |
| 8 | Service, dev-gated routes, audit | Done | `service.py`, `api/routes/dev_code_review.py` |
| 9 | Admin tab and terminal wrapper | Done | `views/code_review.js`, `code_review_model.js`, `cli.py` |
| 10 | Tests, README, PROJECT_STATUS | Done | section 9 |

## 8. Implementation Status

- Implemented: everything in section 7. Routes `/system/dev/code-review/{defaults,runs,runs/{id},runs/{id}/findings,runs/{id}/stop,runs/{id}/resume,runs/{id}/report}`; admin tab "Code Review" under Develop (hidden until the overview reports `dev_tools_enabled`); `pai-code-review run|resume|report`.
- Live evidence (2026-12-11, local Qwen3-32B-AWQ over the OpenAI API, `direct` check): a 38-line file with six planted defects gave 5 confirmed findings (SQL injection, shell injection, unclosed file, mutable default argument, `[0]` on a possibly empty string) after a checklist was added to the review prompt (4 before, and one style nit was rejected by the second check). It missed the division by `len()` of an empty list, so recall on a small model is partial. Two small, well-tested PAI modules gave 0 findings in 23 s.
- Not done: no full run over `src/pai` + `device/src` yet; the Admin AI verifier (`verify: admin`) is covered with a scripted assistant only (it also needs PR #236's navigation tools to be useful); the tab was not clicked through in a browser; `ReviewService.shutdown()` exists but is not wired into the server shutdown (a stopping server cancels the task, which writes its state and reports; resume continues).
- Deviations from the design text: the allowed roots come from `PAI_CODE_REVIEW_ROOTS` (no config key); the circuit breaker also covers the verify phase; the report writes `issues.md` beside `report.md|json`.

## 9. Testing and Validation

All with a **fake LLM** (a scripted object); a live-model test is separate and skipped by default.
- Discovery: root confinement (symlink out, `..`, absolute path), excludes, secrets never listed, binary and oversized files skipped, `max_files`.
- Chunker: ast boundaries and decorators, oversized class/function, syntax error fallback, non-Python files, line numbers exact, stable `chunk.id`.
- Parse: fences, prose around JSON, trailing comma, truncated JSON salvage, unknown severity/category, line clamping.
- Quote check drops an invented finding and counts it; dedupe keeps the higher severity.
- Engine: resume skips done chunks and reviews an edited one; stop and deadline end cleanly; a crash mid-run (task cancelled) resumes; a torn JSONL line is ignored; the circuit breaker stops after N failures; a failed chunk does not stop the run; concurrency never exceeds `workers`.
- Verifier: direct verdict parsing; Admin AI verifier with a scripted assistant; `none` leaves findings pending.
- Routes: 404 when dev tools are off; 403 for non-admin; one active run; stop/resume; report formats; the audit entries.
- Import check: the engine (`packages/pai-code-review`) imports nothing from `pai`, `pai_device` or `pai_update` and only the standard library (`packages/pai-code-review/tests/test_code_review_standalone.py`).
- Acceptance: a run over a small fixture repo with a scripted model produces the expected report; a real run over `src/pai` with the local model finishes or resumes and yields a report (manual).

## 10. Known Limitations and Future Work

- A chunk-at-a-time reviewer misses bugs that span files; the verifier and a later per-package "cross-file" pass reduce this but do not remove it.
- Non-Python languages get line-based chunks only (no symbol-aware context or verification windows beyond line ranges).
- A small model's verdicts are leads, not proof; the report says so.
- Future: review only files changed since a git ref, feed linter/SARIF output in as findings, per-user saved configs, a SARIF export.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial design; data models implemented | Overnight local-model review, reusable on other codebases |
| 2026-12-11 | 1.1 | Implemented: engine, store, report, verifiers, service, dev routes, admin tab, `pai-code-review`; prompt checklist added after a live run | Build per section 7 |
| 2026-12-14 | 1.2 | Admin tab no longer uses inline `style` attributes (ISS-0319): classes in `css/dev_views.css`, bar width set through the CSSOM | The admin CSP (`style-src 'self'`) blocked them, so rows lost their layout |
| 2026-12-22 | 1.3 | The engine and the CLI moved to the standalone `packages/pai-code-review` package (PAI-OBS-013); `service.py` and the routes stay in PAI; model calls go through an http(s)-only opener | The owner wants the engine in other projects |

## 12. References

- [admin_ai_assistant.md](admin_ai_assistant.md), [admin_plugin_lab.md](../02_plugin_system/admin_plugin_lab.md)
- `src/pai/admin_ai/`, `src/pai/api/routes/dev_plugins.py` (gate and background-run pattern), `src/pai/api/admin/static/js/views/llm_test.js` (view pattern)
