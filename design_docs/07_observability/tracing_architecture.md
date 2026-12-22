# Tracing Architecture

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-001 |
| Title | Tracer, spans and the tracing conventions |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/observability`, 53 passed) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [execution_trace.md](execution_trace.md), [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md), [failure_analysis.md](failure_analysis.md); contract page `src/pai/observability/TRACING.md` |
| Implementation references | `src/pai/observability/{tracer,events,decorators,outbound,views,frames}.py`, `server/lifespan.py:29-33,197`, `config/models/tracing.py` |

## 2. Problem

Debugging a distributed agent needs one structured record per request: what was planned, which router decision was made, what each
step and device did, how long and at what cost, and why it failed, without leaking secrets or content.

## 3. Current implementation

**It is a home-grown tracer, not OpenTelemetry.** No `opentelemetry` import or dependency exists in `src/` or `pyproject.toml`
(grep, 2026-12-11), although CLAUDE.md lists "Tracing (OpenTelemetry)" in the tech stack.

- `Tracer` (`tracer.py:231`) is a process singleton (`get_tracer`/`set_tracer`) created in the lifespan with a started `TraceStore`; the previous tracer is restored at shutdown (`lifespan.py:197`). With `store=None` every call returns `NoOpSpan`.
- A **trace** is one request: `start_trace(name, trace_id=..., attributes=...)` -> `TraceSession` writes `trace.start` and `trace.end` (status `completed`/`failed`, or `set_status`). An exception inside writes an `error` event and marks it failed. Traces start in `orchestrator.run|command|execute_action` (trace id = `ExecutionContext.request_id`), `scheduler.run`, `agent.run`, and `managed_server.<op>` (`start_trace` callers: orchestrator.py:320,485,1343, scheduler_service.py:450, agent/runtime.py:232, managed_servers/service.py:577).
- A **span** is `tracer.span(name, **attrs)` (sync or async context manager). Parent/child comes from a `ContextVar` (`_current`); a span with no active trace is a silent no-op. Each span writes `span.start` and `span.end` (duration, error). `set_error("Name: message")` is what makes a trace "failed"; a handled fallback is an attribute, never an error.
- **Events** (`EventKind`): `trace.start|end`, `span.start|end`, `log`, `llm.request|response`, `tool.call|result`, `error`. LLM calls (`log_llm_call`: provider, model, prompt up to 6000 chars, response, tokens, `cost_usd`, route, `prompt_breakdown`) and tool calls (`log_tool_call`: parameters and result masked per capability) are events inside the current span, not spans.
- **Lifecycle traces** for work that outlives a request (transfer, watch, terminal session, managed server): `open_lifecycle` / `resume` / `close_lifecycle`, id from `lifecycle_trace_id(kind, id)` (sanitized, max 80 chars).
- `record_span` writes an already-finished span by trace id (voice STT/TTS recorded outside the request task). `frames.py` records device WebSocket frames as `device.frame.in|out:<type>` spans under the invoke span: bound by request id, at most 200 per invocation, stream frames sampled (first 20, every 25th, last 10), keep-alive and terminal/channel data frames skipped (`_SKIP`), results and parameters masked.
- `@traced("component.operation", attrs=..., result=...)` wraps a sync/async function; helper functions never break the call. `views.py` turns plans, task specs, runtime tasks and results into JSON-safe dicts that never raise. `outbound.host_of(url)` keeps only the host of an outside URL.
- **Conventions** (`TRACING.md`, enforced in part by `tests/observability/test_trace_conventions.py`): span names `<component>.<operation>` lower snake case; ids use `_id` keys; durations `_ms`, counts `_count`; payloads masked; side effects flagged `side_effect=True`; names the tooling depends on are listed (`dag.execute`, `dag.task:<cap>`, `router.resolve`, `orchestrator.route`, `state.snapshot`, `decomposer.decompose`, `task.create|submit|execute`, `capability_selector.select`). The doc keeps its own "known deviations" table (legacy keys such as `task_id`, `prompt_length`).
- **Repeated values** (`tracer.py`): `set_attribute_once(span, key, value)` writes the first value in full and gives an identical repeat a `<key>_same_as_span` pointer; it is used for the router index lists (`capabilities`, `builtin_capabilities`, `online_devices`, `device_plugin_state`, `catalog_capability_counts`, `skipped_combinations`), `device_manager.list_devices.devices`, `planner.plan`, `decomposer.decompose.response`, `orchestrator.chat_reply.capabilities`. `orchestrator.execute_tools` records `task_ids` and a slim per-step `results`. Memos keep only digests and are bounded. A repeat that still gets written (any span end, `log_llm_call`, `log_tool_call`) above `tracing.warn_repeated_min_bytes` (default 1500, 0 = off, reloadable) gets a warning: `code: repeated_value`, `key`, `bytes`, `first_seen_in{span_id,span,key}`, `hint`; the root `trace.end` carries `repeated_value_count` and `repeated_bytes`; one log line per span/key. `ALLOWED_REPEATS` (`dag.execute.tasks`) is exempt because the causal tool and admin UI read it. Admin Traces shows a "Repeated data" chip and highlight rows (`span_highlights.js` `repeatRows`/`repeatSummary`). Tests: `test_attribute_once.py` (4), `test_repeated_value_warning.py` (6), `span_highlights.test.mjs` (+2).
- **Failure attribution fields** (added after trace 194f5523): `dag.execute` records `failed_errors` and `skipped_reasons`; `TraceSession.set_status(status, *, error=None, **end_attributes)` lets the root `trace.end` carry `error`, `failed_steps`, `skipped_count` (`TaskOrchestrator._outcome_for_trace`); `task.create_initialized` carries `plugin_id`; `long_term.get_relevant` records `connect_ms`, `execute_ms`, `fetch_ms`, `row_count`, `keyword_count`. Tests: `test_trace_gaps_194f5523.py` (3).
- **Code references** (`observability/code_refs.py`): a failing span adds `error_origin` (`src/pai/...py:LINE in function`) and `code_refs` (up to 6 repo-relative `{file,line,function}`, innermost first, `pai` frames only; never source text, locals or absolute paths) unless `error_detail` already has them. `views.error_view` exposes both. They exist so the admin assistant can `read_source` the exact line (see [admin_ai_assistant.md](admin_ai_assistant.md)). Tests: `tests/admin/test_admin_ai_code_refs.py` (5, including an end-to-end `reference_not_allowed`).
- **Config** (`config/models/tracing.py`): `persist_dir` (default `data/traces`), `retention_days` (7), `max_frames_per_request` (200), `stream_sample_every` (25) are read (`lifespan.py:29-33`). `tool_results` (`hidden`|`declared`|`full`, default `hidden`) and `warn_repeated_min_bytes` (1500) are read at startup (`lifespan.py`) and by the reload group `tracing`. `tracing.enabled` and `tracing.folder` are NOT read anywhere (grep for `tracing.enabled|tracing.folder` over `src` finds nothing): `config/config.yaml:366-368` sets them, with no effect; tracing is always on. The tracing group is not in the live-reload set.

## 4. Status with evidence

Implemented. `.venv/bin/python -m pytest tests/observability -q -p no:cacheprovider`: **53 passed** (2026-12-11): conventions, frames, views, event-bus handler spans, lifecycle traces, outbound spans, stream trace, terminal trace, documents/notes traces, full values, sensitive masking, redaction rules.

## 5. Known limitations

- Not OpenTelemetry: no OTLP export, no W3C trace context, no sampling. The CLAUDE.md tech-stack row is inaccurate.
- `tracing.enabled` / `tracing.folder` are dead configuration (see above).
- Crossing an `asyncio.create_task` boundary without copying context orphans spans (documented in TRACING.md section 4).
- Trace id equals the request id, which for chat is the client's `Idempotency-Key` when supplied (`chat.py:202`, validated to `[A-Za-z0-9._:-]{1,128}` by `IdempotencyKey`): two users sending the same key write events into one trace id. Admin views and `/why` identify the owner from the first event's `user_id`. Needs verification of impact.
- Every span still writes its attributes in BOTH `span.start` and `span.end` (not changed; the repeat detector does not count start/end of the same span). `tool.call` for device invokes names the plugin because `DeviceExecutor` passes `task.plugin` to `DeviceManager.send(plugin=)` (the invoke frame itself does not carry it).
- Spans carry timings from `time.time()` (wall clock), not a monotonic clock.

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Replaced the placeholder with an audited design | Design docs system |
| 2026-12-11 | 1.2 | Repeated-value dedupe and warning, failure attribution fields, code references on failing spans, tool-result mode | Trace 194f5523 analysis |

## Change history (2026-12-22, low-severity issue sweep)

- ISS-0058 fixed: `tracing.enabled` and `tracing.folder` are deprecated and unused (tracing is always on); `tracing.persist_dir` is the real folder and is set in `config/config.yaml`.
