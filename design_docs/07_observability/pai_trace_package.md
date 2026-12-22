# pai-trace: the tracer and logging setup as a standalone package

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-011 |
| Title | pai-trace: tracer, trace store, redaction and loguru setup as an installable package that imports nothing from PAI |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `packages/pai-trace/tests`, the whole backend suite) |
| Created / Updated | 2026-12-22 / 2026-12-22 |
| Version | 1.0 |
| Related | [tracing_architecture.md](tracing_architecture.md) (PAI-OBS-001), [execution_trace.md](execution_trace.md) (PAI-OBS-002), [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md) (PAI-OBS-004), [logging_and_health.md](logging_and_health.md) (PAI-OBS-006), [trace_diagnostics.md](trace_diagnostics.md) (PAI-OBS-007), [failure_analysis.md](failure_analysis.md) (PAI-OBS-003) |
| Implementation references | `packages/pai-trace/` (`pyproject.toml`, `README.md`, `src/pai_trace/`, `tests/`), `src/pai/observability/profile.py`, `src/pai/observability/__init__.py`, `src/pai/config/models/logging.py` |

## 2. Problem Statement

The tracer, the JSONL trace store, secret redaction and the loguru setup were written for PAI but are generic. The owner wants them
in other projects. They lived in `src/pai/observability/` next to PAI-only modules, and a few imports and built-in rules tied
them to PAI.

## 3. Goals and Non-Goals

### Goals
- One installable package, `pai-trace` (import name `pai_trace`), depending only on `loguru` and `pydantic`.
- PAI keeps behaving exactly as before: same trace files, same masking, same `code_refs`, same logging.
- Application-specific rules are supplied by the application, not built in.

### Non-Goals
- Publishing to PyPI (it installs from the repository path or git, see the package README).
- Moving the PAI-specific modules (views, device frames, trace chains, resource monitor, system stats, component health).
- Moving `pai.causal` or the admin trace viewer (see section 10).

## 4. Current Implementation

### 4.1 What moved (`git mv`, history kept)
`events`, `store`, `tracer`, `redact`, `sensitive`, `code_refs`, `decorators`, `outbound`, `access_redact`, `logging`,
`filters` from `src/pai/observability/` to `packages/pai-trace/src/pai_trace/`; `src/pai/config/models/logging.py` became
`pai_trace/logging_config.py`.

### 4.2 Ties removed
| Tie | Change |
|---|---|
| `tracer.log_llm_call(provider: LLMProviderName, model: LLMModel)` | typed `str` (PAI's StrEnum members still pass; values were already written as plain strings) |
| `sensitive.DEFAULTS` held PAI capability ids | empty in the package; `sensitive.set_defaults(rules)` sets the built-in rules that `reset()` goes back to |
| `redact` had the `pai_enr_` enrollment-secret pattern | `redact.add_pattern(pattern, replacement)` (idempotent, runs before the `key=value` rule) |
| `code_refs` looked only inside the `pai` package (`src/pai/...`) | `code_refs.configure_code_roots({folder: prefix})`; no root = no refs |
| `logging` / `filters` read `pai.config.models.logging.LoggingConfig` | the models live in `pai_trace.logging_config`; `pai.config.models.logging` re-exports them (same classes, config validation unchanged) |

### 4.3 PAI side
- `pai/observability/profile.py`: `install_pai_tracing()` puts back what was PAI-specific (the eight capability rules, the
  `pai_enr_` pattern, `src/pai` as the code root). Idempotent. Called when `pai.observability` is imported, in the server
  lifespan next to `configure_result_capture`, and at import of `tests/conftest.py`.
- PAI code imports the moved modules from `pai_trace.*` (no forwarding modules, so `monkeypatch` of a module attribute
  patches the one real module). `pai.observability` still re-exports `Tracer`, `TraceStore`, `get_tracer`, ...
- Stays in `pai/observability/`: `views.py`, `frames.py`, `chain.py`, `resources.py`, `system_stats.py`,
  `component_health.py`, `TRACING.md`.

### 4.4 Build and tooling
uv workspace member (`[tool.uv.workspace]`, `[tool.uv.sources]`), backend dependency `pai-trace`, `uv.lock`; pytest
`pythonpath` includes `packages/pai-trace/src` (the cached CI environment may not hold it); CI installs
`./packages/pai-trace` wherever it installs the backend (tests, code-standards, versions, plugin-manifests, release-plugin);
`docker/Dockerfile.backend` copies it; ruff, format-new, mypy and bandit cover it; `scripts/run_tests_parallel.py` runs
`packages/pai-trace/tests` and treats `packages/` as backend (mirrored in `tests.yml`).

## 8. Implementation Status

Implemented on branch `refactor/pai-trace-package`.

## 9. Testing and Validation

- `.venv/bin/python -m pytest packages/pai-trace/tests -q`: no module imports `pai` / `pai_device` / `pai_update` (AST check
  and a clean subprocess import of every module); spans written to JSONL with secrets redacted; `@traced`; no store = no-op;
  `add_pattern` once; `set_defaults` survives `reset`; `full` refused in production; `code_refs` follows the configured roots;
  `configure_logging` writes loguru and stdlib records to the app log.
- The whole backend suite (`scripts/run_tests_parallel.py --only backend`) with PAI using the package, including
  `tests/observability`, `tests/admin/test_admin_ai_code_refs.py` (`src/pai/...` refs) and `tests/tasks/test_output_descriptor.py`.

## 10. Known Limitations and Future Work

- `events.trace_channel` still knows PAI's span names (chat, voice, agent...); for other names it returns `""`.
- `pai.causal` (graph builder, root-cause analyzer, replay, proposals) imports nothing from PAI but is written for PAI's span
  vocabulary (`task`, `router.resolve`, `orchestrator.replan`, `device_selector`, capability prefixes). Making it reusable
  means splitting a generic engine (graph, models, rule runner, ranking) from a PAI adapter (span-name mapping, rules, router
  replay). Tracked as ISS-0397.
- The admin trace viewer (`trace_overview_model.js`) is not packaged.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-22 | 1.0 | Initial document | Owner wants the tracer and logging in other projects |

## 12. References

`packages/pai-trace/README.md`, `src/pai/observability/TRACING.md`, `device/` (the other workspace member, same layout).
