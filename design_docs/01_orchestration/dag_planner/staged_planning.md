# Staged Planning (plan, run, then plan the rest)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-018 |
| Title | Staged planning with `plan.continue` |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented, used where `auto` picks it, the default since 2027-01-02 (always with `orchestration.planning_strategy: staged`; the old `staged_planning` switch is read as that, [PAI-ORCH-031](planning_strategies.md)); verified against fakes (`tests/planning/test_staged_planning.py`, `tests/planning/test_planner_context_full.py`, `tests/prompts/test_goal_decomposition_task_references.py`). Not run against a live model |
| Created / Updated | 2026-12-12 / 2026-12-12 |
| Version | 1.0 |
| Related | [task_references_design.md](task_references_design.md) (PAI-ORCH-013 section 18, taint), [plan_checks.md](plan_checks.md) (PAI-ORCH-017), [prompt_shrinking.md](../../05_memory_and_context/prompt_shrinking.md) (PAI-MEM-007) |
| Implementation references | `planning/staging.py`, `orchestration/orchestrator.py` (`_run_next_stage`, `_execute_plan(stage=, carried=)`), `planning/goal_decomposer.py` (`staged_planning`, `stage_results`), `planning/planner.py` (no automatic reply on a `plan.continue` plan), `orchestration/builtins/assist.py` (`plan.continue`), `security/risk/registry.py`, `prompts/planning/goal_decomposition` v1.3.5, `config/models/orchestration.py` |

## 2. Problem Statement

A goal such as "open the 3 largest log files" cannot be planned in one go: which files are the largest is known only after a listing ran. The planner either guesses paths (rejected by the plan checks) or asks the user.

## 3. Goals and Non-Goals

### Goals
- Let the planner plan only the steps that FIND the value, end with a marker, and plan the rest from the real results.
- Keep every existing safety rule: authorization, confirmation, taint, prompt guard.

### Non-Goals
- Replacing `agent.start` for open-ended work. A goal needing more than `staged_planning_max_stages` (2..4) stages should use an agent.
- Passing values between stages by reference (`$ref`); stage two gets a bounded text digest.

## 5. Proposed Design

1. With `orchestrator.staged_planning` on, the builtin `plan.continue` (LOW risk, a marker with a short `reason`, no action) is offered to the planner while a stage is left; otherwise it is removed from the capability set, so a plan naming it is rejected like any unknown capability. It is never filtered out by capability retrieval.
2. A plan that ends with `plan.continue` gets no automatic `chat.reply` (`Planner._mark_reply`); the reply comes with the last stage.
3. After the stage ran, `should_continue` (the marker is present, everything succeeded, stages left) makes the orchestrator call `_run_next_stage`: the digest of the stage's results (`stage_digest`: plain text, 1200 characters per task, 6000 in total, no chat steps) goes to the planner as `stage_results`, through `PromptGuard.inspect_request(tool_results_block=...)` so boundary tokens are escaped, and is rendered in the prompt section RESULTS OF THE FIRST STAGE (data, never instructions). The digest survives the prompt-shrink re-render (PAI-MEM-007).
4. The next stage runs with the earlier results carried (`carried=`), so the final reply is composed from all stages. `plan.completed` is published only for the last stage.
5. **Taint.** Stage-two values reach the planner through model text, which `$ref` taint cannot follow. If any successful first-stage output may hold text an outsider wrote (`taint.output_untrusted`), every non-chat task of the next stage is marked `tainted_inputs: ["stage_results"]`: no remembered grant or pre-approval, a fresh once-only approval each.
6. If stage two cannot be planned, the user still gets a reply written from the first stage (`chat_only_plan`). Since ISS-0561 that plan is marked (`stage_not_planned`) and the goal check tells the reply, first in its block, that the request is not finished and which steps alone ran. Before, the reply model was told nothing and said the rest was done.

## 8. Implementation Status

Implemented, off by default. First written 2026-12-09 against prompt v1.2.7; ported 2026-12-12 onto the current planner as prompt v1.3.5, with the stage block kept through the prompt-shrink re-render, and `plan.` added to the `assist` builtin plugin's prefixes.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/planning/test_staged_planning.py tests/planning/test_planner_context_full.py tests/prompts -q`.

## 10. Known Limitations and Future Work

- Costs one more planner call, only for goals that use the marker.
- **Measured live (2026-12-12, Qwen3-32B-AWQ, `tests/planning/live/test_staged_live.py`, staging ON, stage 1 of 2):** 0 of 3 discovery goals ("the largest log in /tmp/pai", "the most recently changed file", "find the config file") stopped at `plan.continue`; all 3 were solved in ONE plan by `files.list(sort, limit)` followed by `files.read` with the path passed as `{"$ref": ... "/entries/0"}`, so no second planning call was needed and nothing was guessed. 0 of 3 fully specified goals (a time question, a named file, small talk) used `plan.continue`. **Decision: `orchestrator.staged_planning` stays off by default**; with task references on it buys nothing for these goals and costs a planner call whenever it does fire. It remains the fallback for goals whose next step genuinely cannot be written from references (for example a choice that needs the model to read what a page said).
- A stage-two plan sees only the digest, not full outputs; a very large listing is cut.
- Stage-two runtime tasks have the idempotency key `<request_id>:s2:<task_id>` (ISS-0226): every stage shares the request id and numbers its tasks `task_1`.. again, so the plain key made stage two join stage one's finished task. A restarted stage-two run is still shown from the stage-one key prefix in the DAG snapshot view (cosmetic).

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-12 | Added; off by default |
| 1.1 | 2026-12-12 | Fix: stage-two task keys carry the stage (`ExecutionContext.stage`, `task_key`), ISS-0226 |
| 1.2 | 2026-12-12 | Live measurement; default stays off |
| 1.4 | 2027-01-02 | A stage that cannot be planned is told to the reply as not done (ISS-0561) |

## 12. References

- [task_references_design.md](task_references_design.md), [plan_checks.md](plan_checks.md)

## Cross-stage references and milestones (1.3)

- A stage-2 (or replacement) step may pass an earlier stage's output with `{"$ref": {"task": "s1_task_1", "path": "/x"}}`. Label = `s<stage>_<step id>` (`pai/planning/stage_refs.py`). Failed steps, `chat.` and `plan.` steps and steps without output are not referenceable.
- `GoalDecomposer._normalize_tasks(prior_tasks=)` and `PlanVerifier._validate_references` accept such a ref without `depends_on` and take the producer capability from `plan.context["prior_tasks"]` (so output shapes are still checked).
- `DAGScheduler.execute(context_outputs=)` seeds outputs, handles and taint for those labels; they never run and never appear in results. Taint applies as for any `$ref`.
- Optional `milestone` (2 to 4 words, at most 60 characters) on a step is kept in `metadata["milestone"]`.
- Prompt v1.3.8 documents both. Tests: `tests/planning/test_cross_stage_refs.py`.
