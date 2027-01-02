# 07 Observability

| Field | Value |
|---|---|
| Document ID | PAI-OBS-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read; `tests/observability`: 53 passed; `tests/causal`: 56 passed; `tests/admin/test_admin_ai.py`: 27 passed) |

## Responsibilities

Records what the system did (request traces), hides what must not be kept (redaction, per-capability masking), explains failures
(deterministic causal analysis), lets an admin ask questions about them (read-only assistant), and reports process, resource and
component health. It does **not** do audit logging of authorization decisions (security) or LLM cost accounting (llm), though it
carries cost on LLM events.

## Packages

| Package | Role |
|---|---|
| `packages/pai-trace/` (`pai_trace`) | standalone package: `Tracer`, `TraceStore`, redaction, sensitive masking, code refs, loguru setup ([pai_trace_package.md](pai_trace_package.md)) |
| `packages/pai-code-review/` (`pai_code_review`) | standalone package: the code review engine and the `pai-code-review` command ([pai_code_review_package.md](pai_code_review_package.md)); `src/pai/code_review/service.py` is PAI's wiring |
| `src/pai/observability/` | PAI's rules for `pai_trace` (`profile.py`), device frames, views, trace chains, resource monitor, system stats, component health; contract page `TRACING.md` |
| `packages/pai-causal/` (`pai_causal`) | standalone package: causal graph builder with a pluggable span schema, root-cause analyzer with a pluggable rule list, compare, patterns, proposal ledger ([pai_causal_package.md](pai_causal_package.md)) |
| `src/pai/causal/` | PAI's schema, rules, compare differs, router replay and fix proposals for `pai_causal`; `README.md` |
| `src/pai/admin_ai/` | read-only ReAct assistant, source reader; `README.md` |
| `api/routes/observability.py`, `api/routes/admin_ai.py` | `/system/traces/*`, `POST /system/ai/ask` (admin only) |

## Documents

| Document | Scope | Design status | Implementation |
|---|---|---|---|
| [tracing_architecture.md](tracing_architecture.md) (PAI-OBS-001) | tracer, spans, events, conventions, config | Approved (as built) | Implemented (Verified, 53 passed) |
| [execution_trace.md](execution_trace.md) (PAI-OBS-002) | JSONL format, store, blobs, retention, API | Approved (as built) | Implemented (Verified) |
| [failure_analysis.md](failure_analysis.md) (PAI-OBS-003) | `pai.causal`: graph, diagnose, replay, proposals, `/why` | Approved (as built) | Implemented (Verified, 56 passed) |
| [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md) (PAI-OBS-004) | secret redaction, per-capability masking | Approved (as built) | Partially Implemented (error text unredacted) |
| [admin_ai_assistant.md](admin_ai_assistant.md) (PAI-OBS-005) | admin Ask AI | Approved (as built) | Implemented (Verified, 27 passed) |
| [code_review.md](code_review.md) (PAI-OBS-008) | overnight model review of a codebase (dev-only, admin tab + CLI) | Approved (as built) | Implemented (Verified) |
| [trace_diagnostics.md](trace_diagnostics.md) (PAI-OBS-007) | tool-result modes, repeat warning, failure fields, code references for admin_ai | Approved (as built) | Implemented (Verified) |
| [trace_overview.md](trace_overview.md) (PAI-OBS-009) | admin Traces Overview tab: tool/model calls, memory, tasks, planner input; linked traces (`/system/traces/{id}/chain`) | Approved (as built) | Implemented (Verified) |
| [admin_alerts.md](admin_alerts.md) (PAI-OBS-010) | admin Alerts: fixed rules (device offline, provider failing, request failures, usage near limit, database, device resources, cloud server hours), history, feed entries (`/admin/alerts`) | Approved (as built) | Implemented (Verified) |
| [pai_trace_package.md](pai_trace_package.md) (PAI-OBS-011) | the tracer, store, redaction and logging setup as the standalone `pai-trace` package | Approved (as built) | Implemented (Verified) |
| [pai_code_review_package.md](pai_code_review_package.md) (PAI-OBS-013) | the code review engine and CLI as the standalone `pai-code-review` package | Approved (as built) | Implemented (Verified) |
| [script_trace_view.md](script_trace_view.md) (PAI-OBS-014) | admin Traces Script tab: the lines of a script that run now, the values each call got, replay | Approved (as built) | Implemented (Verified) |
| [pai_causal_package.md](pai_causal_package.md) (PAI-OBS-012) | the causal graph engine (builder, analyzer, compare, patterns, ledger) as the standalone `pai-causal` package; PAI's schema and rules stay in `pai.causal` | Approved (as built) | Implemented (Verified) |
| [logging_and_health.md](logging_and_health.md) (PAI-OBS-006) | Loguru, resource monitor, system stats, health | Approved (as built) | Partially Implemented (not covered by tests run here) |

## Related ADRs

None yet. Candidate: whether to adopt OpenTelemetry export or drop it from the documented stack; whether event `error` text must be redacted at the tracer.

## Cross-module dependencies

Everything emits spans (orchestration, executors, devices, memory, documents, voice, transfer, watch, terminal). `pai.causal` reads names and
keys of orchestration spans (`dag.task:*`, `router.resolve`, `state.snapshot`) through `PAI_SCHEMA` for the `pai_causal` engine. Plugin manifests feed `sensitive.load_manifest`. Admin panel JS reads traces.

## CLAUDE.md claim check

| Claim | Result |
|---|---|
| Traces at `data/traces/<date>/<request_id>.jsonl` | Confirmed (`store.py` `_persist`; sample file read). Lifecycle traces use `<kind>_<id>`. |
| Tech stack "Tracing (OpenTelemetry)" | **Contradicted**: no OpenTelemetry code or dependency (grep `src`, `pyproject.toml`). |
| `pai.causal` stdlib only, offline, read-only, replay admin only, `/why` own requests only | Confirmed (imports; `observability.py` routes use `get_current_admin`; `assist.py` `_diagnose` owner check). |
| Admin AI read-only, admin only, six read tools + source tools, tool output is untrusted data | Confirmed (`tools.py`, `source.py`, `assistant.py` `_observe`, `admin_ai.py`). |
| Package READMEs (`admin_ai`, `causal`): "Traces are already redacted when stored" (not a CLAUDE.md claim) | **Partly contradicted**: attributes are redacted, `TraceEvent.error` is not (reproduced). |

## Known gaps (module level)

- Event `error` text is stored unredacted; no PII redaction.
- `tracing.enabled` and `tracing.folder` config keys are unused; no OpenTelemetry.
- `GET /system/traces` reports a page-length `total`; trace id can collide across users when the client reuses an Idempotency-Key.
- `observability/filters.py` is dead; logs have no redaction layer.
- Causal tests use synthetic traces only; logging/health/system stats untested here.

## Not audited

Admin panel JavaScript (`api/admin/static/js/`, traces, graph and AI widget), `tests/admin/js`, the live admin AI test, `prompts/admin/assistant`,
per-component span coverage listed in TRACING.md section 6 (not checked span by span), `views.py` field by field, `system_stats` GPU paths on real hardware,
`tests/leaks`, `ResourceMonitor` config defaults, and the Flutter side of `/why`.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audit: sources read, tests run, six documents written |
| 2026-12-11 | 1.1 | Added trace_diagnostics.md (PAI-OBS-007); tracing, redaction and admin_ai docs updated |
| 2026-12-15 | 1.2 | Added trace_overview.md (PAI-OBS-009) |
| 2026-12-17 | 1.3 | Added admin_alerts.md (PAI-OBS-010) |
| 2026-12-22 | 1.4 | Added pai_trace_package.md (PAI-OBS-011) |
| 2026-12-22 | 1.5 | Added pai_code_review_package.md (PAI-OBS-013) |
| 2026-12-22 | 1.5 | Added pai_causal_package.md (PAI-OBS-012) |
| 2027-01-02 | 1.6 | Added script_trace_view.md (PAI-OBS-014) |
