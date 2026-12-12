# Plan Persistence

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-020 |
| Title | Persisted plans: the `plans` table, interrupted-plan sweep, read API |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented: record on start and end, parent link between stages, startup sweep, `GET /plans`. Resuming an interrupted plan and plan versions (replans) are later roadmap items that build on it |
| Created / Updated | 2026-12-12 / 2026-12-12 |
| Version | 1.0 |
| Related | [task_lifecycle.md](task_lifecycle.md) (PAI-ORCH-007), [execution_records_and_provenance.md](execution_records_and_provenance.md), [../dag_planner/staged_planning.md](../dag_planner/staged_planning.md) (PAI-ORCH-018) |
| Implementation references | `storage/models.py` (`PlanModel`), `storage/repositories/plan.py` (`PlanRepository`), `plans/record.py` (`plan_row`, `spec_record`, `spec_from_record`), `orchestration/orchestrator.py` (`_execute_plan` wrapper, `_record_plan_started/_ended`, `_sweep_interrupted_plans`, `_run_next_stage(parent_plan_id=)`), `api/routes/plans.py`, `app_context.py` |

## 2. Problem Statement

A `Plan` was a dataclass that lived only inside one request's coroutine. After a restart there was no trace of what the planner had decided or how far it got; only the individual runtime tasks survived (and their dependents never ran). Nothing could say "this plan was interrupted", and there was no place to hang plan versions or a resume.

## 3. Goals and Non-Goals

Goals: keep every plan (the strategy) durably, with its stage and parent; end it with an honest status; show a plan that was running when the server died as `interrupted`; let the owner read their plans.

Non-goals (separate items): resuming a plan; replacement plans (`version`, `superseded`); per-attempt output records.

## 4. Design

`plans` table (`PlanModel`, created by `create_all`, no migration): `id`, `goal_id` (the request id: one goal, several plans), `user_id`, `session_id`, `parent_plan_id`, `version` (1 until replans exist), `stage`, `kind` (`initial` | `stage` | `replan`), `status`, `goal`, `tasks` (JSON list of steps), `outcome` (ids of completed and failed steps), `extra` (plan metadata), timestamps.

Statuses: `created`, `executing`, `completed`, `failed`, `interrupted`, `cancelled`, `superseded`. `PlanRepository.set_status` never moves a plan that already ended (`completed`, `failed`, `cancelled`, `superseded`), so a late "interrupted" cannot overwrite "completed"; `interrupted` itself can still be moved (a later resume).

What is stored: the goal text and the steps (`plans/record.spec_record`: id, capability, parameters, dependencies, limits, `retryable`, metadata). What is NOT: the planning context (conversation, recalled memory, device lists) and `requires_confirmation`: the confirmation gate is decided at run time from the manifest and the user's grants, never from stored data, so a stored plan can never carry an approval.

`TaskOrchestrator._execute_plan` is a thin wrapper around `_execute_plan_body`: it writes the row before the first step and closes it after the last (`completed` / `failed`; a cancelled request closes as `interrupted`). Stage N of a staged request records `parent_plan_id` = stage N-1. All recording is best effort: a database error is logged and never fails the request.

At startup `TaskOrchestrator.initialize` calls `PlanRepository.mark_live_interrupted()`: a plan still `created`/`executing` belongs to a process that no longer exists.

API (`/plans`, owner only, someone else's = 404): `GET /plans?status=&goal_id=&limit=` (newest first; `goal_id` lists a request's stages in order) and `GET /plans/{id}`.

## 8. Implementation Status

Implemented 2026-12-12.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/plans tests/server/test_plans_api.py -q`: record round trip and what is left out, size cap, ownership, ended plans never moved, startup sweep, stage ordering and parent, the orchestrator hooks (start, end, failed, cancelled, broken database, no repository), the API on the real app including a restart on the same database.

## 10. Known Limitations and Future Work

1. Plans run by `execute_action` (direct actions, agents, schedules) have no `Plan` and are not recorded.
2. A plan is recorded when it starts executing, not when it is created: a request that fails during planning leaves no row (the chat message and trace record that).
3. `tasks` is a snapshot of the planned steps; the live state of each step is in the `tasks` table, joined by request id and step id (`<request_id>:<step id>` idempotency key, with a stage infix for stage 2+).
4. Nothing re-runs an `interrupted` plan yet.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-12 | Added |

## 12. References

[task_lifecycle.md](task_lifecycle.md), [../../ISSUES.md](../../ISSUES.md) (ISS-0003, ISS-0235).
