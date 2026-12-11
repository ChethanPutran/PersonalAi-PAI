# Task Lifecycle (TaskManager)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-007 |
| Title | Runtime tasks: lifecycle, retry, recovery |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [dependency_resolution.md](../dag_planner/dependency_resolution.md), [execution_records_and_provenance.md](execution_records_and_provenance.md) |
| Implementation references | `src/pai/tasks/manager.py` (`TaskManager`, `run`, `retry`, recovery, `_confirm_gate`, `apply_authorization`, `manifest_retryable`, `manifest_execution`), `lifecycle.py` (`TaskLifecycle`, `InvalidTaskTransition`, `TaskControlError`), `models.py` (`Task`, `TaskStatus`, `TaskRetryPolicy`, `TaskResult`), `store.py` (`TaskStore`), `serialization.py`, `user_errors.py`, `values.py` |

## 2. Current implementation

- Runtime `Task` is separate from the planner's `TaskSpec`. Statuses: `created`, `initialized`, `queued`, `running`, `paused`, `completed`, `failed`, `cancelled`, `retrying`, `pending` (`TaskStatus`).
- `TaskManager.run(spec, ...)` builds the runtime task, applies authorization (`apply_authorization`), pauses at a confirmation gate (`_confirm_gate`, publishes `task.awaiting_confirmation`), executes through the executor manager and publishes task events. A repeated `run` with the same idempotency key (`request_id:spec_id`) joins the existing task (client retry, DAG re-drive, recovery).
- Retry: `retry_count` / `max_retries`, backoff via `schedule_retry`; a task is retryable only if its manifest says so (`manifest_retryable`); a user retry of a FAILED task grants one more attempt (`TaskManager.retry`). A retry reuses the same task row and resolved parameters.
- Recovery after restart: a non-retryable task already dispatched is failed as interrupted; one never dispatched is queued again.
- Output: results are stored on the task; `describe_output` (`values.py`) summarises them (kind, size, sha256, never the value) for traces.
- Errors shown to users are mapped to stable codes and plain messages (`user_errors.py`).
- Control: pause/resume/cancel through `TaskLifecycle`, refused with `TaskControlError` codes when state or capability does not allow.

## 3. Implementation status

Implemented and verified by passing tests (2026-12-11): `tests/tasks/` (apply_authorization persistence, confirm trace, legacy rows, non-retryable failures, retryable opt-out, task fail undelivered, trace id, user errors, output descriptor, repository), `tests/orchestration/test_builtin_executor_retry.py`. Integration (`tests/integration/test_retry_idempotency_recovery.py`, `test_retry_visibility.py`, `test_task_controls.py`) exists, not run in this pass.

## 4. Limitations

- No attempt identity or earlier-result retention: a retry mutates the same task (ISS-0003).
- `manager.py` is 1497 lines (ISS-0004).
- Not audited in depth: task persistence layer (`storage/`), push-completion path (`test_complete_via_push.py` exists).

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
