# Trace Diagnostics (tool results, repeat warnings, failure fields, code references)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-007 |
| Title | What a trace must hold to explain a failed request |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/observability`, `tests/admin/test_admin_ai_code_refs.py`, `tests/admin/js`) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [tracing_architecture.md](tracing_architecture.md), [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md), [admin_ai_assistant.md](admin_ai_assistant.md), [failure_analysis.md](failure_analysis.md) |
| Implementation references | `src/pai/observability/{tracer,sensitive,views,code_refs}.py`, `executors/device.py`, `devices/manager.py`, `config/models/tracing.py`, `config/reload.py`, `admin_ai/tools.py`, `api/admin/static/js/span_highlights.js`; PRs #206 and #207 |

## 2. Problem Statement

Trace 194f5523 was a failed request that could not be diagnosed from its own trace:
- `tool.result` only recorded that a frame was sent, never the plugin output, so the cause (a reference into an enveloped `files.list` result) needed a guess.
- The same device list, capability list, plan and results were copied into several spans (about 12% of a 204 KB trace).
- The root `trace.end` said `failed` without saying why; failing spans did not say where in the code they failed.
- Dumping tool output is a privacy risk, so a debugging switch must not be on in production.

## 3. Goals and Non-Goals

### Goals
- Show real tool output when an operator asks for it, and never in production.
- Write each large value once and warn when a trace repeats data.
- Put the failure reason and the failing code location in the trace, so the admin assistant can `read_source` the line.

### Non-Goals
- PII redaction (see [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md)).
- Changing the event format or the store ([execution_trace.md](execution_trace.md)).
- Fixing the causes of slowness the new fields reveal (ISS-0204, ISS-0205).

## 4. Current Implementation

### 4.1 Tool-result capture mode
`tracing.tool_results` (`hidden` | `declared` | `full`, default `hidden`; reloadable through the `tracing` live group) is applied by `sensitive.mask_result`:
- `hidden`: a fixed marker, nothing of the output.
- `declared`: what the manifest and the built-in `DEFAULTS` rules leave visible (`sensitiveResult` still masks).
- `full`: the secret-redacted output. **Refused when `app.environment` is production** (falls back to `hidden`, logged by `configure_result_capture`).
`DeviceExecutor` logs the real plugin output once in its `finally` block (`tracer.log_tool_call`); the old ack `tool.result` written after the frame send is skipped for `invoke` frames. Secret redaction runs in every mode.

### 4.2 Written once, warned when repeated
- `set_attribute_once(span, key, value)` writes the first value in full; an identical later value gets `<key>_same_as_span`. Used for router index lists, `device_manager.list_devices.devices`, `planner.plan`, `decomposer.decompose.response`, `chat_reply.capabilities`. `execute_tools` records `task_ids` and a slim `results`. Only digests are kept, in bounded memos.
- A repeat that is still written above `tracing.warn_repeated_min_bytes` (default 1500, 0 = off, reloadable) is flagged on the span: `code: repeated_value`, `key`, `bytes`, `first_seen_in{span_id,span,key}`, `hint`. The root `trace.end` gets `repeated_value_count` and `repeated_bytes`; one log line per span and key. `ALLOWED_REPEATS` (`dag.execute.tasks`) is exempt because the causal tool and the admin UI read it.
- Admin Traces: a "Repeated data" chip and highlight rows (`span_highlights.js`).

### 4.3 Failure attribution
`dag.execute`: `failed_errors`, `skipped_reasons`. Root `trace.end`: `error`, `failed_steps`, `skipped_count` (`TraceSession.set_status(status, *, error=None, **end_attributes)`, `TaskOrchestrator._outcome_for_trace`). `task.create_initialized`: `plugin_id`. `long_term.get_relevant`: `connect_ms`, `execute_ms`, `fetch_ms`, `row_count`, `keyword_count`.

### 4.4 Code references
`code_refs(exc, limit=6)` returns repo-relative `{file, line, function}`, innermost first, `pai` frames only; never source text, locals or absolute paths. `Span.__exit__` adds `error_origin` (`file:line in function`) and `code_refs` to any failing span (unless `error_detail` already has them); `views.error_view` exposes both. The admin assistant's `trace_errors` rows and `diagnose` return them and both tool descriptions tell the model to `read_source` those locations. The admin prompt was not versioned; the tool descriptions carry the instruction.

## 8. Implementation Status

Implemented and merged: #206 (all of 4.1 to 4.4) and #207 (planner uses `set_attribute_once`).
Not done: every span still writes its attributes in both `span.start` and `span.end`, on purpose (ISS-0206: measured 3.6% to 5.6% of a trace after the dedupe; delta-only end events would change the file format every reader and the admin UI depend on, for a small gain); the dev stack needs `tracing.tool_results: full` set by an admin (Admin > Settings).
Found later (trace 6faad075): `decomposer.decompose.capabilities` was repeated between a first call and its replan (the warning caught it); now written with `set_attribute_once` (the replan is a nested call, so the inner span points to the outer). `tool.call` now names the plugin (ISS-0206). The 3.5 s first memory query was the vector store loading its embedding model lazily, not the SQL stores (ISS-0205).

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/observability tests/admin/test_admin_ai_code_refs.py tests/admin/test_admin_ai.py -q`; `node --test tests/admin/js`.
- `test_tool_result_capture.py` (7): the three modes, production refusal, device output logged once.
- `test_attribute_once.py` (4), `test_repeated_value_warning.py` (6): dedupe, warning shape, allow-list, root counts.
- `test_trace_gaps_194f5523.py` (3): failure fields on `dag.execute` and `trace.end`.
- `test_admin_ai_code_refs.py` (5): refs are repo-relative, no source or absolute paths; an end-to-end `reference_not_allowed` shows `src/pai/planning/dag_scheduler.py:<line> in _resolve_task_references` and `SourceReader` opens that line.
- Re-applying the dedupe to the recorded 204 KB trace saved about 11.7% (device and capability lists 3.4%, plan and result copies 8.3%).

## 10. Known Limitations and Future Work

- `full` writes user data into trace files: keep it for a dev stack; trace contents also go to the `admin_ai` model.
- The repeat detector compares digests of whole values; a value repeated with one field changed is not flagged.
- Start/end attribute duplication stays (see section 8). `tool.call` now names the plugin: `DeviceExecutor` passes `task.plugin` to `DeviceManager.send(..., plugin=)`; the wire frame is unchanged.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Record the features added after trace 194f5523 |

## 12. References

[tracing_architecture.md](tracing_architecture.md), `src/pai/observability/TRACING.md`, ISS-0201 to ISS-0206.
