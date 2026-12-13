# Cancelling a Whole Request

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-024 |
| Title | Cancel a whole running request (`POST /plans/{id}/cancel`, `POST /tasks/dag/{request_id}/cancel`) |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented (unit and API tests; not exercised against a live device) |
| Created / Updated | 2026-12-13 / 2026-12-13 |
| Version | 1.0 |
| Related | [staged_planning.md](staged_planning.md) (PAI-ORCH-018), [replan_on_failure.md](replan_on_failure.md) (PAI-ORCH-022), [../execution_engine/plan_persistence.md](../execution_engine/plan_persistence.md), [../request_pipeline.md](../request_pipeline.md) (a message sent while a goal runs), [../../06_executors/device_executor_protocol.md](../../06_executors/device_executor_protocol.md) |
| Implementation references | `orchestration/orchestrator.py` (`cancel_request`, `is_cancel_requested`, `_execute_plan`, the staged and replan guards), `planning/dag_scheduler.py` (`kill_run`), `api/routes/plans.py` (`cancel_plan`), `api/routes/tasks.py` (`cancel_dag_request`) |

## 2. Problem Statement

A running request could only be cancelled one step at a time (`POST /tasks/dag/{request_id}/tasks/{spec_id}/cancel`) or by an administrator (`kill_run` behind the admin panel). A user who changed their mind had to cancel every step, and nothing stopped the request from planning a next stage or a replacement plan afterwards. The `cancelled` plan status existed in the repository but nothing ever set it.

## 3. Goals and Non-Goals

Goals: one call stops a whole request; steps not started never start; running steps are told to stop; nothing further is planned for it; the plan record says `cancelled`.

Non-goals: undoing steps that already completed (no rollback or compensation); forcing a step that cannot be cancelled once started; editing a goal in place (see section 10); cancelling while the request is still being planned (see section 10).

## 4. Design

`TaskOrchestrator.cancel_request(request_id, user_id)`:

1. The live run is looked up by request id (`DAGScheduler.owner_of`). None means nothing is running (finished, or never ran here). Someone else's run raises `PermissionError`; both routes answer 404 for it, the same as for an unknown id, so a request id is never an existence oracle.
2. The request id is remembered in a bounded set (1000, oldest forgotten): `is_cancel_requested`.
3. `DAGScheduler.kill_run` does the work: pending nodes first (so stopping a running node cannot let a dependent start), then running ones, each through the existing per-node `cancel`. The device is sent the `control` cancel frame and its ack is awaited (module 06). A capability whose `CancelMode` is `none` cannot be cancelled once started: it keeps running and is counted in `not_cancellable`, never forced.
4. The request then unwinds normally. `_execute_plan` sees the mark and records the plan as `cancelled` (the result carries `cancelled: true`); the staged-planning loop does not plan another stage; `replan_on_failure` does not replace the steps that were cancelled. The reply is composed as usual from what each step ended as, so the user is told what ran and what was cancelled.

Routes (owner only): `POST /plans/{plan_id}/cancel` (404 unknown, someone else's or no live run; 409 `plan_not_running` when the plan already ended) and `POST /tasks/dag/{request_id}/cancel`. Both return how many steps were cancelled while pending, cancelled while running, could not be cancelled and had already finished.

## 8. Implementation Status

Implemented 2026-12-13.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/orchestration/test_cancel_request.py tests/server/test_plans_api.py tests/admin/test_dag_snapshots.py -q`: the mark and its bound, owner check, the plan ends `cancelled` only when the user cancelled, the API's owner/409/404 answers, and `kill_run` itself (pending first, a second kill finds nothing).

## 10. Known Limitations and Future Work

1. A request that is still being PLANNED has no DAG run to kill; cancelling it needs the session run (`session_runs`) mapped to a request id. Today a message sent while the goal is planned replaces it (`busy_session_policy: amend`).
2. Changing a goal while it ACTS is "cancel, then send the new message": the new run re-plans from scratch. Reusing the outputs of steps that already completed (the resume machinery already carries them, ISS-0238) and a diff of old and new goal are not built.
3. A cancelled step may already have had its effect on the device (`abandoned` cancel outcome); nothing is rolled back.
4. A run recovered after a restart is not reachable through these routes (only live runs); the admin kill still handles it.
5. No chat slash command or voice phrase maps to it yet.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-13 | Added |

## 12. References

[../../ISSUES.md](../../ISSUES.md) (ISS-0259).
