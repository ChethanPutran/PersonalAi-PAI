# Plan Persistence

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-020 |
| Title | Persisted plans: the `plans` table, interrupted-plan sweep, read API |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented: record on start and end, parent link between stages, startup sweep, `GET /plans`, and resuming an interrupted plan (`POST /plans/{id}/resume`, `DAGScheduler.execute(prior_outputs=)`). Replacement plans after a failure are a later roadmap item that builds on the same version fields |
| Created / Updated | 2026-12-12 / 2026-12-12 |
| Version | 1.1 |
| Related | [task_lifecycle.md](task_lifecycle.md) (PAI-ORCH-007), [execution_records_and_provenance.md](execution_records_and_provenance.md), [../dag_planner/staged_planning.md](../dag_planner/staged_planning.md) (PAI-ORCH-018) |
| Implementation references | `storage/models.py` (`PlanModel`), `storage/repositories/plan.py` (`PlanRepository`), `plans/record.py` (`plan_row`, `spec_record`, `spec_from_record`), `orchestration/orchestrator.py` (`_execute_plan` wrapper, `_record_plan_started/_ended`, `_sweep_interrupted_plans`, `_run_next_stage(parent_plan_id=)`), `api/routes/plans.py`, `app_context.py` |

## 2. Problem Statement

A `Plan` was a dataclass that lived only inside one request's coroutine. After a restart there was no trace of what the planner had decided or how far it got; only the individual runtime tasks survived (and their dependents never ran). Nothing could say "this plan was interrupted", and there was no place to hang plan versions or a resume.

## 3. Goals and Non-Goals

Goals: keep every plan (the strategy) durably, with its stage and parent; end it with an honest status; show a plan that was running when the server died as `interrupted`; let the owner read their plans.

Non-goals (separate items): replacement plans after a failure (the `version` / `superseded` fields are used by resume and will be by replanning); per-attempt output records live in `task_attempts` (PAI-ORCH-008).

## 4. Design

`plans` table (`PlanModel`, created by `create_all`, no migration): `id`, `goal_id` (the request id: one goal, several plans), `user_id`, `session_id`, `parent_plan_id`, `version` (1 until replans exist), `stage`, `kind` (`initial` | `stage` | `replan`), `status`, `goal`, `tasks` (JSON list of steps), `outcome` (ids of completed and failed steps), `extra` (plan metadata), timestamps.

Statuses: `created`, `executing`, `completed`, `failed`, `interrupted`, `cancelled`, `superseded`. `PlanRepository.set_status` never moves a plan that already ended (`completed`, `failed`, `cancelled`, `superseded`), so a late "interrupted" cannot overwrite "completed"; `interrupted` itself can still be moved (a later resume).

What is stored: the goal text and the steps (`plans/record.spec_record`: id, capability, parameters, dependencies, limits, `retryable`, metadata). What is NOT: the planning context (conversation, recalled memory, device lists) and `requires_confirmation`: the confirmation gate is decided at run time from the manifest and the user's grants, never from stored data, so a stored plan can never carry an approval.

`TaskOrchestrator._execute_plan` is a thin wrapper around `_execute_plan_body`: it writes the row before the first step and closes it after the last (`completed` / `failed`; a cancelled request closes as `interrupted`). Stage N of a staged request records `parent_plan_id` = stage N-1. All recording is best effort: a database error is logged and never fails the request.

At startup `TaskOrchestrator.initialize` calls `PlanRepository.mark_live_interrupted()`: a plan still `created`/`executing` belongs to a process that no longer exists.

API (`/plans`, owner only, someone else's = 404): `GET /plans?status=&goal_id=&limit=` (newest first; `goal_id` lists a request's stages in order) and `GET /plans/{id}`.

## 4a. Resuming an interrupted plan

`POST /plans/{id}/resume` (owner only; 404 unknown or someone else's; 409 `not_interrupted` / `already_taken` / `not_resumable`; 503 when plans are not recorded). Only a plan whose status is `interrupted` can be resumed.

1. `TaskOrchestrator.prepare_resume` validates and CLAIMS the plan: it moves it from `interrupted` to `superseded` with one conditional UPDATE, so two simultaneous resumes cannot both run it (the second gets `already_taken`).
2. The steps of the plan are rebuilt from its record (`spec_from_record`; `requires_confirmation` is never stored). The outputs of steps that already COMPLETED come from `task_attempts` (`latest_completed_outputs`, newest wins, across the original run and earlier resumes: every plan row of the goal keeps its request id in `extra`). An attempt whose output was too big to keep is not reusable and runs again.
3. The new plan is version N+1 of the same goal (`kind: resume`, `parent_plan_id` = the interrupted plan) and runs under a FRESH request id with the user as origin and `pre_approved=False`: every step that did not complete goes through authorization and the approval dialog exactly like a new request. Nothing the user approved before the restart exists any more; only stored outputs carry over.
4. `DAGScheduler.execute(prior_outputs=)` does not run a reused step: it counts as completed (`DagResult.reused`), its dependents read its stored output (`$ref` included), and taint is computed as for a step that ran (an untrusted capability, a step that read a tainted one, or `tainted_inputs` on the spec).
5. The route answers 202 at once (a risky step may wait for the user) and the orchestrator runs the job in its task tracker (shutdown cancels it and its plan closes as `interrupted`, so it can be resumed again). When it ends, the reply is added to the plan's chat session by the route with its own committing session (the orchestrator's chat repository only reads).
6. **Steps an earlier run still owns are joined, not re-sent (ISS-0269).** `TaskManager.recover_unfinished` re-queues in-flight tasks at startup under their original idempotency key (`<request_id>:[s<N>:]<spec id>`); a resume runs under a fresh request id, so it used to send such a step a second time under a different key (the device could not de-duplicate: reproduced as three sends of one step). `prepare_resume` now asks `TaskManager.adoptable_tasks` for the plan's steps (those without a stored output) and puts step id -> runtime task id in `ExecutionContext.adopted_tasks` (`ResumeJob.adopted`, `adopted` in the result); `TaskManager.run` joins that task (`join_existing`) instead of creating one. Adopted: a task still unfinished, one that completed, and one recovery REFUSED to re-send (`INTERRUPTED_NOT_RETRYABLE`: not retryable and it had reached a device, so it may already have run; the step is reported failed with that reason and the user decides). Not adopted: a task that failed or was cancelled for any other reason (the step runs again, as before) and a step with no task. Only the newest request that has a task for the step counts. Tests: `tests/integration/test_resume_vs_recovery.py`.

## 4b. Request timeline (ISS-0264)

`GET /plans/{goal_id}/timeline` (`pai/plans/timeline.py`, read-only, owner only, someone else's or unknown = 404) turns the stored plans of one
request into an ordered history: per plan its stage, kind (`initial` / `stage` / `replan`), a plain title, status and steps (id, name,
capability, dependencies, status `completed|failed|pending|cancelled|interrupted|superseded|not_run`), plus totals. Step status comes from the
plan's `outcome` lists; step parameters are left out. It reports what the stored rows say: it does not replay anything and has no per-step
times yet (the plan has start/end only). Tests: `tests/plans/test_timeline.py`, `tests/server/test_plans_api.py`.

## 8. Implementation Status

Implemented 2026-12-12.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/plans tests/server/test_plans_api.py -q`: record round trip and what is left out, size cap, ownership, ended plans never moved, startup sweep, stage ordering and parent, the orchestrator hooks (start, end, failed, cancelled, broken database, no repository), the API on the real app including a restart on the same database.

## 10. Known Limitations and Future Work

1. Plans run by `execute_action` (direct actions, agents, schedules) have no `Plan` and are not recorded.
2. A plan is recorded when it starts executing, not when it is created: a request that fails during planning leaves no row (the chat message and trace record that).
3. `tasks` is a snapshot of the planned steps; the live state of each step is in the `tasks` table, joined by request id and step id (`<request_id>:<step id>` idempotency key, with a stage infix for stage 2+).
4. A plan is resumed on request, or automatically at startup only when `orchestrator.auto_resume_interrupted` is on (off by default; [durable_state.md](durable_state.md) section 5.3, ISS-0270); nothing else resumes one (a step whose outcome is unknown, such as a timeout, must not be re-run unattended). A step that was running when the server died has no completed attempt, so it runs again: for an `irreversible` capability the user is asked first like any other run.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-12 | Added |
| 1.1 | 2026-12-12 | Resume an interrupted plan (`prepare_resume`, `run_resume`, `POST /plans/{id}/resume`, `prior_outputs`) |
| 1.2 | 2026-12-15 | `run_resume` runs inside its own `orchestrator.resume` trace (it had none: every span was a no-op) with an `orchestrator.follow_up` link to the interrupted request (PAI-OBS-009 1.2, ISS-0390) |

## 12. References

[task_lifecycle.md](task_lifecycle.md), [../../ISSUES.md](../../ISSUES.md) (ISS-0003, ISS-0235).
| 1.2 | 2026-12-13 | `GET /plans/{goal_id}/timeline` (ISS-0264) |
| 1.3 | 2026-12-13 | A resume joins tasks an earlier run still owns instead of re-sending them (section 4a step 6) | ISS-0269 |
