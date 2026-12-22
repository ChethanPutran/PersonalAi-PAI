# Task Lifecycle (TaskManager)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-007 |
| Title | Runtime tasks: lifecycle, retry, recovery |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented; Verified for retry, recovery, controls; defects F8-F12, F17 |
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
- Errors shown to users are mapped to stable codes and plain messages (`user_errors.py`). `reference_*` and `references_disabled` map to `plan_reference_error` ("internal problem, not your fault"), see [task_references_design.md](../dag_planner/task_references_design.md) section 30. `task.create_initialized` now carries `plugin_id`.
- Control: pause/resume/cancel through `TaskLifecycle`, refused with `TaskControlError` codes when state or capability does not allow.

## 3. Implementation status

Implemented and verified by passing tests (2026-12-11): `tests/tasks/` (apply_authorization persistence, confirm trace, legacy rows, non-retryable failures, retryable opt-out, task fail undelivered, trace id, user errors, output descriptor, repository), `tests/orchestration/test_builtin_executor_retry.py`. Integration (`tests/integration/test_retry_idempotency_recovery.py`, `test_retry_visibility.py`, `test_task_controls.py`, `test_recovery_repository.py`, `test_device_dag_flow.py`) was run in the deep audit: 26 passed.

## 4. Limitations

- No attempt identity or earlier-result retention: a retry mutates the same task (ISS-0003).
- `manager.py` is 1497 lines (ISS-0004).
- Not audited in depth: task persistence layer (`storage/`), push-completion path (`test_complete_via_push.py` exists).

## Deep audit 2026-12-11

Run (2026-12-11): `tests/tasks` plus the five integration files, all passed (see [test_traceability.md](../test_traceability.md)). Read line by line:
- Idempotency join: concurrent `run()`s of one key are serialized until the runtime task is stored (ISS-0140, fixed in process; no unique DB column, so a second backend process could still race); the key ignores content (F9); lookup loads every task of the session and is not indexed (F12).
- Timeout and caller cancellation do not reach the device (F10, reproduced: the fake device only ever receives `invoke`); with ISS-0018 a retry after a timeout can run the action twice.
- A once-approved task asks again on every retry (F11, reproduced: 3 approvals, 3 attempts).
- Cancel during backoff and recovery behave as documented (F14, F15 refuted as risks; `test_T5`).
- `retry_count` on a spec is the budget and 0 means the default 3 (F17). `mark_retrying` clears result, error and `dispatched_at` (ISS-0003 as built).
- `TaskRepository.recover_orphaned` (dead code, F16) was deleted (ISS-0231); restart recovery is `TaskManager.recover_unfinished`.
- A recovered DEVICE task (plugin + device id) now waits for its device to be connected before it is re-sent (`_wait_for_task_device`, released by `DeviceManager.on_connect` -> `TaskManager.device_connected`, or after `recovery_device_wait_seconds`, default 300 s, then sent anyway as before); a task cancelled or finished while it waited is not sent. Before, recovery ran before devices reconnected, so the first re-send hit a dead connection and burned retry budget (ISS-0242).

Full list with reproductions: [deep_audit_findings.md](../deep_audit_findings.md); test mapping: [test_traceability.md](../test_traceability.md).

- **The idempotency key is a UNIQUE database column (ISS-0251).** `tasks.idempotency_key` (nullable, unique index `ix_tasks_idempotency_key`; NULL for tasks made without a key) is written by `TaskRepository.create/upsert`; a second create with the same key raises `DuplicateIdempotencyKey` (also in the in-memory `TaskStore`) and `TaskManager.run` finds the stored task and joins it. The in-process `_creating` claim stays the first guard; the column catches two workers or a restart racing. `upgrade_schema` adds the column, backfills it from each row's payload and creates the index; where old rows share a key the NEWEST keeps it and older ones stay NULL (nothing is deleted). Tests: `tests/tasks/test_idempotency_key_unique.py`.
- **An approval does not survive a restart (by design, tested).** `requires_confirmation` stays set on a task after the user approved it, and the approval itself is only an event (`task.confirmation_resolved`): nothing durable records it, and `pre_approved` is not persisted. A task recovered after a restart therefore pauses again behind the confirmation gate (`task.awaiting_confirmation`) and sends nothing to the device until the user approves it again; a remembered grant (session / always) still applies as for any run. Test: `tests/integration/test_retry_idempotency_recovery.py::test_a_task_approved_before_a_restart_asks_again_and_is_not_sent_without_a_new_approval` (ISS-0246).

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-11 | 1.1 | Deep audit section, statuses updated | Deep audit second pass |
| 2026-12-12 | 1.2 | Idempotent create is serialized per key in `TaskManager.run` (`_creating`); the "not atomic" limitation is closed for one process | ISS-0140 |
| 2026-12-12 | 1.3 | `TaskRepository.save` cannot move a task out of COMPLETED/CANCELLED (`StaleTaskWrite`); a late result after a cancel is dropped | ISS-0229 |
| 2026-12-12 | 1.4 | Dead `recover_orphaned` removed | ISS-0231 |
| 2026-12-12 | 1.5 | A retry after a lost device may move the task to another device that is authorized without asking again (`_reselect_device`) | ISS-0241 |
| 2026-12-12 | 1.6 | A recovered device task waits for its device to reconnect before it is re-sent | ISS-0242 |
| 2026-12-12 | 1.7 | Documented and tested: an approval given before a restart does not carry over | ISS-0246 |
| 2026-12-13 | 1.8 | The task JSON (`serialize_task`) also carries `step_id` and `stage` (from the idempotency key, `tasks.attempts.split_key`; null / 1 for a task no plan created); with `trace_id` (the request id) a client joins a task to `GET /plans/{request_id}/timeline` (PAI-FE-008 T8) | Tests: `tests/tasks/test_task_trace_id.py` |
| 2026-12-22 | 1.9 | `TaskManager.run` stores a fingerprint of the step (capability + parameters, `content_hash` in the task metadata); a request/step id already held by a task with different content runs as its own task (key `...#<fingerprint>`) instead of joining the old one. Test: `tests/integration/test_retry_idempotency_recovery.py` | ISS-0146 |
