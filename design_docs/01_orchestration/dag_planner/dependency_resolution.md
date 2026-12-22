# Dependency Resolution and DAG Execution

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-004 |
| Title | `DAGScheduler`: ordering, skipping, cancel and kill |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented; Verified (DAG tests + 26 integration tests passed 2026-12-11); small defects F13 |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [task_graph_design.md](task_graph_design.md), [task_lifecycle.md](../execution_engine/task_lifecycle.md) |
| Implementation references | `src/pai/planning/dag_scheduler.py` (`DAGScheduler.execute`, `_with_implied_dependencies`, `_resolve_task_references`, `cancel`, `kill_run`, `_detect_cycle`, `_runtime_ids`, `_persist`), `dag_models.py` (`DagSnapshot`, `NodeStatus`, `DagRunStatus`, `CancelOutcome`, DAG events) |

## 2. Current implementation

- `execute(...)` builds a `_DagRun` (live bookkeeping: started/finished/skipped sets, per-spec futures, node snapshots) and runs each ready task through `TaskManager.run`, concurrently when dependencies allow. Cycles are rejected (`_detect_cycle`, DFS); unknown dependencies are reported (`_unknown_deps`).
- When a task fails or is skipped, `_propagate_skips` skips its dependants with a reason (`SkippedTask`); results are returned as `DagResult` with a `DagStatus`.
- `_with_implied_dependencies` adds the producer of every `$ref` to `depends_on`, so a plan from another source that forgot it still runs in order.
- Just before running a task, `_resolve_task_references` replaces references with the producer's output so authorization, the confirmation dialog and audit see real values (see [task_output_transfer.md](task_output_transfer.md)).
- Controls: `cancel(request_id, spec_id)` returns `CancelOutcome` (`cancelled_running`, `cancelled_pending`, `not_cancellable`, ...); `kill_run`; interrupted runs on shutdown are archived for recovery (`interrupted`, `_overlay_interrupted`, `_kill_recovered`).
- Admin views: `snapshot`, `list_runs`; finished runs persisted by `_persist` to a history store with a short in-memory cache.
- The runtime task for a spec is found through its idempotency key `"<request_id>:<spec_id>"` (`_runtime_ids`).
- `cancel_llm_on_failure` behaviour: tested in `test_dag_cancel_llm_on_failure.py`.

## 3. Implementation status

Implemented and verified: `tests/planning/test_dag_scheduler.py`, `test_dag_cancel_llm_on_failure.py` (pass 2026-12-11); integration `tests/integration/test_device_dag_flow.py`, `test_task_controls.py`, `test_recovery_repository.py` pass (deep audit, 26 passed across five integration files).

## 4. Limitations

- Identity of a task is `request_id:spec_id`; no attempt dimension ([execution_records_and_provenance.md](../execution_engine/execution_records_and_provenance.md)).
- No conditional edges or fan-out; failure always skips dependants (a decision, see [ADR-0002](../../99_architecture_decisions/ADR-0002-typed-dataflow-proposal-triage.md)).
- `dag_scheduler.py` is 848 lines with run bookkeeping, history persistence and admin views in one class.

## Deep audit 2026-12-11

Run: `tests/planning/test_dag_scheduler.py`, `test_dag_cancel_llm_on_failure.py` pass; integration `test_device_dag_flow.py`, `test_task_controls.py`, `test_recovery_repository.py`, `test_retry_idempotency_recovery.py`, `test_retry_visibility.py` = 26 passed.

Read line by line: bookkeeping is single-threaded on one event loop, so ready-launch, `_propagate_skips`, `cancel` of a pending node and `kill_run` (pending first, then running) cannot interleave inside a loop step; a pending node cancelled by the user is added to `skipped` and its dependants follow at the next iteration. Cancelling a running node cancels the runtime task and the node's future, and sets `user_cancelled` so a DB error while unwinding is still reported as cancelled. Cycles raise `RuntimeError` (no `DagResult`).

Defects: duplicate ids inside one `execute()` are collapsed with a warning, the earlier task never runs and the run reports completed (F13; the verifier and decomposer refuse duplicates, so only a plan that bypasses them reaches this). `_runs[request_id]` is overwritten by a second overlapping `execute()` with the same id and removed by the first to finish (F13). Reproductions: `b_adversarial.py` sections 1 and 7.

Full list with reproductions: [deep_audit_findings.md](../deep_audit_findings.md); test mapping: [test_traceability.md](../test_traceability.md).

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-11 | 1.1 | Deep audit section, statuses updated | Deep audit second pass |
| 2026-12-12 | 1.2 | The live-run registry keeps overlapping runs of one request id reachable | ISS-0234 |
| 2026-12-22 | 1.3 | Verified: duplicate ids (ISS-0232) and overlapping runs (ISS-0234) are both refused/handled with tests; ISS-0151 closed | ISS-0151 |
