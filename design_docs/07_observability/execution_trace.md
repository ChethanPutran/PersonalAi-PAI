# Execution Trace (storage and access)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-OBS-002 |
| Title | Trace storage format, retention and access |
| Module | [07 Observability](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (Verified: `tests/observability`, 53 passed) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [tracing_architecture.md](tracing_architecture.md), [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md), [failure_analysis.md](failure_analysis.md) |
| Implementation references | `src/pai/observability/store.py` (`TraceStore`), `events.py`, `api/routes/observability.py` (`/system/traces`) |

## 2. Current implementation

**Format** (verified against a real file under `data/traces/2026-11-07/`): one file per trace, `data/traces/<UTC day>/<trace_id>.jsonl`,
one JSON object per line, the dict of a `TraceEvent`: `trace_id, span_id, parent_span_id, kind, name, timestamp (epoch s), duration_ms, attributes{}, error`.
The root span id is the literal `"root"`; other span ids are 16 hex characters. Cut values keep a marker `…[+N, full:<ref>]`; the full text sits in
`data/traces/<day>/<trace_id>.blobs/<ref>.txt` (`<ref>` = first 16 hex of sha1 of the redacted text).

**`TraceStore`**: ring buffer of 500 traces (`max_traces`) with at most 2000 events each, a `TraceSummary` per trace (name, user id, status, event and error counts,
`has_llm`, `has_tool`, summed tokens and cost, goal text 200 chars, voice mode, `channel` and `device_id`), live SSE subscriber queues (512 events each, oldest dropped), and an
async writer: events go to a 5000-entry queue (overflow is silently dropped, best effort), flushed every 2 s or 200 events, appended to the day file chosen by the
first event of the batch. `start()` sweeps old day folders and rehydrates up to `max_traces` files from the last `retention_days` (7). `stop()` wakes subscribers, flushes with a 5 s bound.
`channel` (`trace_channel`: voice mode, else `origin` chat/schedule/agent/plugin, else the trace name: `agent.run` agent, `scheduler.run` schedule, `orchestrator.command` command, `orchestrator.execute_action` action, `managed_server.*` system; empty when unknown) and `device_id` (`source_device_id`, else `device_id`, 80 chars) come from the `trace.start` attributes as stored, never re-read; `GET /system/traces` adds `device_name` from the device registry (empty for a deleted device). ISS-0379.
Retention deletes whole UTC day folders older than `retention_days` (blobs included); other folder names are left alone.

**Blobs** (`put_blob`/`get_blob`/`restore_full`): ids validated by regex (no path traversal), 1 000 000 char cap, 8 MB in-memory LRU cache, redacted again on write.

**Access** (all admin only, `get_current_admin`): `GET /system/traces` (filters: user, status, has_error, has_llm, has_tool, limit <= 500, offset), `/stream` (SSE), `/{trace_id}`, `/{trace_id}/export`, `/{trace_id}/full/{ref}`,
graph/diagnose/replay/proposals ([failure_analysis.md](failure_analysis.md)), export that restores every cut value. `/why` gives a user their own failed request (cause only).

## 3. Status with evidence

Implemented. `tests/observability/test_full_values.py` (marker, spill, blob validation, sweep removes only old day folders with their blobs, export restores cut values), `test_lifecycle_trace.py`, `test_stream_trace.py`. 53 passed.

## 4. Known limitations

- `GET /system/traces` returns `"total": len(traces)` of the page, not the match count (`api/routes/observability.py:45-55`): pagination cannot show a true total.
- Persistence is best effort: a full write queue drops events from disk (still in memory and to subscribers); a crash loses up to 2 s of events. A trace spanning midnight lands in the day file of each flush batch's first event, and rehydration reads by file mtime.
- Traces are on local disk, unencrypted, readable by anyone with file access; they can contain user goals, LLM prompts (6000 chars; full text in blobs), reply text and device results (masked only for the capabilities that declare it). See [redaction_and_sensitive_data.md](redaction_and_sensitive_data.md).
- Memory: 500 traces x 2000 events with attributes up to thousands of characters is a large worst case; `tests/leaks` watches growth but was not run here.
- `causal/README.md` says graphs live as long as the trace "(`admin.history_retention_days`)"; the trace store uses `tracing.retention_days`. The admin history setting belongs to a different store (`AdminHistory`).
- Rehydrated traces are never re-redacted: whatever an older version wrote stays.

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Replaced the placeholder with an audited design | Design docs system |

## Change history (2026-12-22, low-severity issue sweep)

- ISS-0062 fixed: `GET /system/traces` `total` is `TraceStore.count_traces(...)` (the match count, not the page length); test `packages/pai-trace/tests/test_tracing.py`.
- ISS-0063 fixed: a run under an Idempotency-Key uses `IdempotencyKey.request_id` (hash of user, session, key) as its request and trace id, so two users with the same header value never share a trace; test `tests/orchestration/test_idempotency.py`.
