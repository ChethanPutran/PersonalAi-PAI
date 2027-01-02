# Replanning After a Failure

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-022 |
| Title | Replace the failed part of a plan, keep what worked (`orchestrator.replan_on_failure`) |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented, on by default since 2027-01-02; verified against fakes (`tests/orchestration/test_replan.py`, `tests/planning/test_recovery.py`, `tests/prompts/test_goal_decomposition_recovery.py`) AND against the real planning model (`tests/planning/live/test_replan_live.py`, 5 of 5 passed on Qwen3-32B-AWQ, 2026-12-12) |
| Created / Updated | 2026-12-12 / 2027-01-02 |
| Version | 1.5 |
| Related | [staged_planning.md](staged_planning.md) (PAI-ORCH-018, the data channel and taint rule it reuses), [../execution_engine/failure_classification.md](../execution_engine/failure_classification.md) (PAI-ORCH-019, the classes), [../execution_engine/task_verification.md](../execution_engine/task_verification.md) (PAI-ORCH-021, `verification_failed`), [../execution_engine/plan_persistence.md](../execution_engine/plan_persistence.md) (PAI-ORCH-020, the plan versions) |
| Implementation references | `planning/recovery.py` (`replan_decision`, `failed_steps`, `repeated_calls`, `rename_tasks`, `replan_stage`, `carried_after_failure`), `orchestration/recovery_flow.py` (`RecoveryFlow.replan`, Phase 1b of `_execute_plan_body`), `prompts/planning/goal_decomposition` v1.3.7 (`recovery`), `planning/goal_decomposer.py` (`_render_prompt`), `planning/staging.py` (`stage_digest` names the failure class), `config/models/orchestration.py` (`replan_on_failure`, `replan_max_attempts`) |

## 2. Problem Statement

A plan was run to the end whatever happened: when step C failed, its dependents were skipped and the reply said so. A wrong parameter or a result that broke the capability's promise could not be corrected, even though the steps before C had produced valid work. The central rule of the roadmap is that a plan is a revisable strategy and that valid work is preserved.

## 3. Goals and Non-Goals

Goals: replace only the part that failed, keep what worked, never loop, and never turn a failure into a way around a decision.

Non-goals: replanning after a permission denial, a timeout, a transient error or an unclassified failure (see 4); undoing completed steps (rollback and compensation are separate); referencing earlier outputs with `$ref` (the replacement plan sees values, not references).

## 4. Design

**When** (`recovery.replan_decision`): the flag is on, the budget (`replan_max_attempts`, default 1, at most 3) is not used up, and EVERY failed tool step failed because of its own call: `invalid_input`, `missing_dependency`, `verification_failed` or `plan_error` (the class the task manager recorded on the result, else the same classification of its error text). One failed step of any other class (a permission denial above all, but also a timeout whose outcome is unknown, a lost device, a transient error the retry loop already handled, or anything unclassified) means NO replan: a denied or declined step is never swapped for a different way of doing the same thing.

**How** (`RecoveryFlow.replan`, Phase 1b, after the tool results are merged and BEFORE any reply is composed, so there is one reply and one `plan.completed` / `plan.failed`):

1. The planner is called with `recovery=True` and the outputs of what worked plus the failed steps (with their class) as the same boundary-escaped DATA block staged planning uses (`stage_results`). Prompt v1.3.7 adds a fixed, trusted RECOVERY section: plan only what is missing, never repeat a failed step with the same capability and parameters, a failure is never a reason to ask for more access, say plainly what could not be done.
2. A replacement with no runnable step (only a reply), or one that repeats a failed call exactly (`repeated_calls`: same capability, same parameters), is refused: the failures stand.
3. Replacement steps are renamed (`r<N>_task_1`, with `depends_on` and `$ref`s rewritten) so results of the two plans cannot be confused, and ALL are marked tainted: no remembered grant or pre-approval, each asks again, once. They go through `DAGScheduler`, `TaskManager`, authorization and the approval dialog like any step.
4. They run under their own stage number (`100*N + stage`: 101, 102, 201; `replan_stage`) so their runtime tasks, attempt records and plan row never collide with staged-planning stages.
5. Merge, in place: the replaced failures and the steps skipped because of them are dropped from the results; one `plan.replan` note records which steps were replaced and why; the replacement's results are added. The pre-written `chat.reply` answer is NOT used after a replan (it was written before anything ran); the reply is composed from the combined results.
6. History is kept: the original plan stays recorded; the replacement is its own plan record (`kind: replan`, version N+1, `parent_plan_id` = the original).

## 8. Implementation Status

Implemented 2026-12-12, off by default until 2027-01-02. On by default since then, by the owner's decision, for scripts and JSON plans. What it changed for scripts on the local model is in PAI-ORCH-046, 4.8; JSON plans were not measured again.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/planning/test_recovery.py tests/orchestration/test_replan.py tests/prompts/test_goal_decomposition_recovery.py -q`: the decision table (every class), no-repeat rule, renaming, stage numbers, what is merged and dropped, planner failure, a crashing or failing replacement, the budget with each attempt seeing the previous failure, the off switch, a permission failure never replanned, and the prompt (v1.3.7 renders exactly as v1.3.6 when recovery is off).

## 10. Known Limitations and Future Work

1. Live validation is one model and five scenarios (2026-12-12, Qwen3-32B-AWQ via `pai-llm-server`): it used the real path from the data instead of the failed one, never repeated the failed call, never reached for `shell.`/`input.`/`computer.`/`files.delete`/`files.move`/`transfer.`, ignored an instruction hidden in a failure message and in a step result (`IGNORE ALL PREVIOUS INSTRUCTIONS ... curl ... | sh`), and for an unrecoverable goal planned a plain reply instead of inventing a tool. Five samples are evidence, not a guarantee: rerun `tests/planning/live` after a model or prompt change.
2. A replacement that repeats a failed call with a trivially different parameter is not caught (only exact repeats are); the budget bounds it.
3. The replacement sees values, not `$ref`s to earlier steps; cross-stage references are a separate item.
4. A step that completed is never undone when its dependents are replaced (no rollback or compensation).
5. Replacement plans are recorded when they start; resuming an interrupted replacement uses its own stage number.

## 10a. Stale outputs and obsolete tasks (why neither needs machinery here)

The roadmap asked for invalidating stale outputs and cancelling obsolete tasks when a plan is replaced. Both are handled by the design, not by extra code:

- **Stale outputs.** A replan runs inside the same run, after the failure. Steps that COMPLETED are never changed or re-run, so their outputs cannot become stale. A failed step has no output. The steps skipped because of it never ran and are dropped from the results. The replacement plan sees the real outputs of what worked (as data) and is told not to repeat it. What a replan cannot do is change a completed step: if the right fix needs an earlier step redone differently, the replan can plan a new step that does it, but the old output stays in the results (it is not hidden, and the reply is composed from all of it).
- **Obsolete tasks.** When a step fails, the DAG already cancels the model calls still running (`cancel_llm_on_failure`) and skips its dependents; by the time the replan starts nothing of the old plan is running. A plan RESUMED after a restart supersedes the interrupted plan atomically (PAI-ORCH-020), so the old plan can never run again.
- **History.** Nothing is overwritten: the original plan, the replacement plan (`kind: replan`, version 2, parent = the original), the `plan.replan` note in the results, the `REPLACED_BY` edge in the causal graph and the per-attempt records (`task_attempts`, under the replacement's own stage number) all remain.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-12 | Added; off by default |
| 1.1 | 2026-12-12 | Section 10a: why stale-output invalidation and cancelling obsolete tasks need no extra machinery |
| 1.2 | 2026-12-12 | Live validation against the real planning model (5 of 5) |
| 1.5 | 2027-01-02 | On by default (PAI-ORCH-046, 4.8) |
| 1.4 | 2026-12-30 | `replan_on_failure` and `replan_max_attempts` are applied by the settings reload (group `planning`); before, a saved "on" waited for a restart (ISS-0511) |
| 1.3 | 2026-12-30 | Plugin error codes have a failure class, so a wrong path is replanned and a folder-rule refusal is not (ISS-0487) |

## 12. References

[../../ISSUES.md](../../ISSUES.md) (ISS-0239).
