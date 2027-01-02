# Redaction and Sensitive Data in Traces

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-004 |
| Title | What traces hide: secret redaction and per-capability masking |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (rules work as designed; error text and content are not covered, see section 5) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [tracing_architecture.md](tracing_architecture.md), [execution_trace.md](execution_trace.md); plugin manifests: [manifest_and_schema](../02_plugin_system/manifest_and_schema.md) |
| Implementation references | `src/pai/observability/redact.py`, `sensitive.py`, `frames.py` (`mask_frame`), `tracer.py` (`_clip`, `log_tool_call`), `store.py` (`put_blob`), `plugins/manager.py:65` |

## 2. Problem

Traces are persisted for days and read by admins and an LLM (admin AI). They must not retain credentials, nor the private content of
a capability (text typed, file content read), while staying useful.

## 3. Current implementation

Two layers, both applied before an event is stored (`Span`/`TraceSession` attributes go through `_clip` = `redact` then `truncate`):

1. **Secret redaction by pattern and key** (`redact.py`). `redact_text` replaces: `sk-...`, `Bearer ...`, Google `AIza...`, JWTs, `pai_enr_...` enrollment secrets, GitHub tokens, Slack tokens, AWS key ids, PEM private keys, and `password|secret|api_key|access_token|...` `=`/`:` assignments inside free text. `redact` walks dicts/lists (depth 8) and hides any STRING/dict/list value under a sensitive key name (`password`, `token`, `authorization`, `cookie`, `credentials`, `otp`, `pin`, ... or a suffix such as `_secret`, `_api_key`, `_token`); numbers and booleans are never hidden so `max_tokens` stays readable.
2. **Per-capability masking** (`sensitive.py`): `DEFAULTS` hide the typed text of `keyboard.type`, `computer.type`, `clipboard.write`, the content of `files.write`, and the OUTPUT of `clipboard.read`, `files.read`, `contacts.search`, `contacts.get`. Plugin manifests may add `sensitive: true` per parameter and `sensitiveResult: true`; `load_manifest` runs when the plugin manager loads a manifest (`plugins/manager.py:65`) and rules only ever add (`register`). `mask_parameters`/`mask_result` are used by `log_tool_call`, the views and device frames. Parameters that were filled from another task's output (task references) show `***value from an earlier task***` via a context variable (`referenced_parameters`).
3. **Tool-result capture mode** (`tracing.tool_results`, `sensitive.configure_result_capture`, reloadable through the `tracing` live group). One switch decides what a `tool.result` event stores for a plugin or built-in output: `hidden` (default, a fixed marker, nothing of the output), `declared` (only what the manifest/built-in rules leave visible; the `DEFAULTS` and `sensitiveResult` masks still apply) or `full` (the redacted output, for debugging). `full` is refused when `app.environment` is production and falls back to `hidden` (logged). Secret redaction (layer 1) still runs in every mode. `sensitive.reset()` sets `declared` so unit tests keep their old behaviour; the module default is `hidden`. The device executor logs the REAL plugin output once (`DeviceExecutor`, `finally`, `tracer.log_tool_call`); the earlier post-send ack `tool.result` is no longer written for `invoke` frames (it carried only "sent"). Tests: `tests/observability/test_tool_result_capture.py` (7).
4. **Blobs** are redacted again when written (`put_blob`), so a direct caller cannot bypass it.

Policy stated in TRACING.md: content (what a person typed, note/document/OCR text, file and log paths, terminal I/O) must never go in a span; only sizes, counts, ids, kinds, and hosts of URLs.

## 4. Status with evidence

`.venv/bin/python -m pytest tests/observability -q -p no:cacheprovider`: 53 passed, including `test_redaction_rules.py` (key names, suffixes, nested values, counts stay readable, free-text patterns, blob redaction, state snapshot copies only named fields, router decision record has only ids/ranks/reasons) and `test_sensitive.py` (built-in rules, manifest rules, tool call events). I also reproduced the gap below on a scratch `TraceStore` (no disk).

## 5. Known limitations and issues

- **The `error` field of events is not redacted.** `Span.__exit__`, `TraceSession.__exit__`, `log_llm_call(error=)`, `log_tool_call(error=)` and `frames._write(error=)` put the exception/error text straight into `TraceEvent.error`. Reproduced: `RuntimeError("fail password=hunter2 Bearer abcdefghijklmnopqrstuv")` inside a span is stored verbatim in `span.end`, `error` and `trace.end` events (and written to the JSONL file), while the same string as an attribute is redacted. Exception messages from providers and plugins can quote credentials or URLs. `/why`, the causal graph and the admin AI read these strings.
- Pattern redaction covers common token shapes only; a secret without a telling key or prefix passes. It is not PII redaction: names, e-mail addresses and phone numbers in goals, prompts and replies are stored (goal 200 chars in the summary; prompt/response 6000 chars, full text in blobs).
- Only 8 capability ids have built-in masking; no manifest in the registry declares `sensitive`/`sensitiveResult` (already recorded as ISS-0038).
- LLM prompts (`log_llm_call`) include recalled memory, attachments text and tool results; they are redacted for secrets only.
- `sensitive._rules` is process-global and additive; there is no way to un-mask except `reset()` (tests).

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-11 | 1.2 | Tool-result capture mode `tracing.tool_results` (hidden / declared / full, full refused in production) | Trace 194f5523 could not be diagnosed without the plugin output |
| 2027-01-02 | 1.3 | With `full`, the values a script works out for a step are kept on `script.prepare:*` (`views.passed_values_view`); in the other modes only their source, kind and size, as before | The Script tab (PAI-OBS-014) |
