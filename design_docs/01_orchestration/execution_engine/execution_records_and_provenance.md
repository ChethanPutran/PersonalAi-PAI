# Execution Records and Provenance

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-008 |
| Title | Per-attempt execution ids, stored output record, queryable provenance |
| Module | [01 Orchestration](../README.md) |
| Status | Proposed (one design for `TODO.md` items 5, 6 and 8, because all three share the attempt id) |
| Implementation status | **Partly implemented 2026-12-12**: the per-attempt output record (`task_attempts`, `TaskAttemptRepository`, `GET /tasks/{id}/attempts`) is built; the attempt number is on the trace spans (2027-01-02); `$ref` across stages from the record and the provenance rows are not built |
| Created / Updated | 2026-12-11 / 2026-12-12 |
| Version | 0.2 |
| Related | [task_lifecycle.md](task_lifecycle.md), [task_output_transfer.md](../dag_planner/task_output_transfer.md), [ADR-0002](../../99_architecture_decisions/ADR-0002-typed-dataflow-proposal-triage.md) |
| Implementation references (current, to be extended) | `tasks/models.py` (`Task.idempotency_key`, `retry_count`), `tasks/manager.py` (`run`, `retry`), `planning/dag_scheduler.py` (`_runtime_ids`), `tasks/values.py` (`describe_output`, `OutputDescriptor`), `observability` (`dag.task` spans with `inputs`), `src/pai/causal/` |

## 2. Problem

- A runtime task is identified by `request_id:spec_id`. A retry mutates the same row, so earlier attempts and their results are not kept and nothing says which attempt produced a value another task consumed.
- `describe_output` descriptors exist only in traces; nothing persisted can answer "which execution produced this value?".
- `dag.task` spans carry `inputs` records, but they are not queryable, so `pai.causal` cannot reliably build `PRODUCED`/`CONSUMED` edges or detect "empty or wrong upstream value".

## 3. Goals and non-goals

Goals: (1) an attempt number on each execution so attempts are distinguishable and an earlier successful result is never overwritten; (2) a persisted record per completed task with descriptor facts only; (3) a provenance row per resolved input linking consumer to source attempt; (4) admin route and `pai.causal` use.

Non-goals (rejected, see ADR-0002): staged/transactional publishing, the 12-state machine, 11 new tables, event-bus result storage. **Values are never stored**, only hashes and descriptors.

## 4. Current implementation

As described above; none of the three exists. This document is the plan.

## 5. Proposed design

1. **Attempt id.** Idempotency key becomes `request_id:spec_id:attempt` (extended with resolved-input hash, per design sec. 7). "A retry reuses the resolved parameters" stays. Show attempts in trace and admin task view. Starting point: the retry code in `TaskManager` and `DAGScheduler._runtime_ids` (which today strips the prefix `request_id:` to get the spec id and must learn the new suffix).
2. **Output record** (new table in the existing storage layer plus a migration in `storage/migrations.py`): task id, request id, spec id, attempt, kind, size, sha256, media type, file or artifact id, created at; retention rule configurable; never the value. Built from `OutputDescriptor`.
3. **Provenance** (after 1 and 2): per resolved input: consumer request/spec/attempt, source request/spec/attempt, parameter, path, kind, size, sha256, untrusted flag. Admin route to read; `pai.causal` consumes it.

Compatibility: existing rows have no attempt suffix; reading must accept both (see `tests/tasks/test_legacy_task_rows.py` for the legacy-row pattern).

Security: hashes only; owner-scoped reads (a user sees only their own requests; admin route is admin-only); sensitive-output capabilities keep only the kind (`OutputDescriptor.sensitive`).

## 6. Alternatives considered

Full output-manifest commit protocol and 11 tables: rejected (ADR-0002). Keeping provenance only in traces: current state, insufficient for queries and causal edges.

## 7. Implementation plan

| Step | Task | Status |
|---|---|---|
| 1 | Attempt number on runtime task; key change; legacy compatibility | Not Started |
| 2 | Output record model, repository, migration, retention | Not Started |
| 3 | Provenance rows from `_resolve_task_references` | Not Started |
| 4 | Admin route, `pai.causal` PRODUCED/CONSUMED edges and rule | Not Started |
| 5 | Tests (see below) | Not Started |

## 8. Acceptance criteria

A retried task shows two attempts; the first successful output record survives a later failed attempt; a consumer's provenance names the exact source attempt; no stored column contains a value; legacy rows still load; causal replay reports an empty upstream value using the provenance.

## 9. Open questions

Retention default; whether the record is created for failed attempts (needed to show what a failed attempt produced: nothing); key format change vs separate column (`idempotency_key` is also parsed by `trace_id_of`, `tasks/serialization.py`, which splits at the first `:` so a suffix is safe for it).

## Deep audit 2026-12-11

The "current implementation" above is confirmed (ISS-0003): the key is `request_id:spec_id`, `Task.mark_retrying` clears `result`, `error` and `dispatched_at`, and `retry()` plus the backoff path reuse the same row (reproduced in the rig: one task id across three attempts). Additional facts a design must handle: the key is not a database column (only in the JSON payload) and `find_by_idempotency_key` scans the session (F12); `dispatched_at` being cleared means a resent attempt looks undispatched to recovery; a key that ignores content (F9). The attempt id should be added together with an indexed key (F8).

Full list with reproductions: [deep_audit_findings.md](../deep_audit_findings.md); test mapping: [test_traceability.md](../test_traceability.md).

## 10. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 0.1 | Initial proposal | Design docs system; combines TODO items 5, 6, 8 |
| 2026-12-11 | 1.1 | Deep audit section, statuses updated | Deep audit second pass |
| 2026-12-12 | 0.2 | Per-attempt output record built: `task_attempts` table (`TaskAttemptModel`; task id, request id, step id, stage, attempt number, status, failure class, `may_have_run`, error, executor, device, output capped at 256 KiB with its sha256 and size), `tasks/attempts.py` (pure row builder), `TaskAttemptRepository` (`record`, `for_task`, `for_request`, `latest_completed_outputs(stage=)`), `TaskManager` records every completed and failed attempt best-effort, `GET /tasks/{id}/attempts` (owner only). Not built: reads from the record by later work (resume, cross-stage references) and the attempt id on `dag.task` spans | ISS-0003, ISS-0236 |
| 2027-01-02 | 0.4 | The attempt number of the record is on the spans: `attempt` on `task.execute` and `task.scheduler_call` (which counted retries only), `runtime_task_id` + `attempt` on `dag.task`, and in the result's metadata. `tests/tasks/test_attempt_on_spans.py` | ISS-0003 |
| 2026-12-12 | 0.3 | The record is read back: `latest_completed_outputs` (several request ids, newest wins) feeds `prepare_resume` and `DAGScheduler.execute(prior_outputs=)`. Not built: `$ref` across stages from the record, the attempt id on trace spans | ISS-0238 |

