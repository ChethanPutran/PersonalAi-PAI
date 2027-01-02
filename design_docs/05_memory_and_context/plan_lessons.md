# Plan Lessons (what a plan needed corrected, remembered as closed-set codes)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-MEM-009 |
| Title | Remembering plan mistakes as a closed set of pitfall codes |
| Module | [05 Memory and context](README.md) |
| Status | Approved |
| Implementation status | Implemented, off by default (`orchestrator.plan_lessons`); verified against fakes (`tests/planning/test_plan_coverage.py`, `tests/memory/test_memory_pipeline.py`). Not run against a live model |
| Created / Updated | 2026-12-12 / 2026-12-12 |
| Version | 1.0 |
| Related | [memory_safety_guard.md](memory_safety_guard.md) (PAI-MEM-004), [recall_for_prompts.md](recall_for_prompts.md), [plan_checks.md](../01_orchestration/dag_planner/plan_checks.md) |
| Implementation references | `planning/lessons.py` (`Pitfall`, `HINTS`, `classify`, `hints`), `planning/planner.py` (`plan.metadata["corrections"]`), `memory/procedural.py` (`Workflow.pitfalls`), `memory/manager.py` (`store_interaction(pitfalls=)`, `recall_for_prompt`), `memory/recall_models.py`, `orchestration/orchestrator.py`, `config/models/orchestration.py` |

## 2. Problem Statement

The planner corrects a bad plan at most `MAX_REPLANS` (2) times per request (broken JSON, a path taken from a listing, an unknown capability, a missing device or step). Each correction costs a model call, and the next request for the same kind of goal makes the same mistake again, because nothing carries over.

## 3. Goals and Non-Goals

### Goals
- When a plan needed a correction and the corrected plan then ran successfully, remember WHAT KIND of mistake it was and warn the planner next time for a similar goal.
- Store nothing free-form: only a code from a closed set, so a user, a tool or a model can never write text into memory through this path.

### Non-Goals
- Storing the checker's message, the model's plan or any user text.
- Replacing the in-request correction loop (it still runs; this only saves later corrections).

## 5. Proposed Design

1. `Planner.create_plan` collects every checker message that led to a re-plan (validation errors, verifier issues, coverage and device gaps, the listing-as-path hint). If at least one re-plan happened, `plan.metadata["corrections"]` is `classify(messages)`: codes from the closed `Pitfall` enum (`broken_json`, `file_parameter`, `unknown_capability`, `reference_not_allowed`, `wrong_device`, `missing_dependency`, `missing_step`; a replan adds `step_bad_input`, `step_needed_missing`, `step_result_check`, see 1a). `classify` matches substrings of messages that PlanVerifier / GoalDecomposer write themselves; unrecognised text is ignored.
1a. **Lessons from a replan** (`orchestrator.replan_on_failure`, PAI-ORCH-022): when steps failed because of their own call and a replacement ran, `lessons.from_failure_classes` maps the failure classes the task manager recorded to fixed codes (`invalid_input` -> `step_bad_input`, `missing_dependency` -> `step_needed_missing`, `verification_failed` -> `step_result_check`; every other class, a permission denial, a timeout or a lost device included, teaches nothing) and appends them to the ORIGINAL plan's `plan.metadata["corrections"]`. They are stored with the procedure only when the whole run then succeeded, like the others, and the planner later reads the fixed hint text, never the error.

2. After a SUCCESSFUL run the orchestrator passes those codes to `store_interaction(pitfalls=...)`, only when `orchestrator.plan_lessons` is on. `MemoryManager` writes them through `remember_procedure`, so the usual `MemoryGuard` applies. `ProceduralMemory.add_workflow` validates every code against the enum (anything else raises) and keeps at most `MAX_PITFALLS` (5) per workflow.
3. Recall returns the codes on `RecalledProcedure.pitfalls`; `recall_for_prompt` adds one fixed-text `KNOWN PITFALL: <hint>` line per code beside `KNOWN PROCEDURE`. The text comes from `HINTS` in code; a stored code that is not in the enum is skipped.

## 8. Implementation Status

Implemented behind `orchestrator.plan_lessons` (default off). The first version was written against an older planner; it was ported onto the current planner on 2026-12-12 without the staged-planning parts it was originally mixed with.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/memory/test_memory_pipeline.py tests/planning/test_plan_coverage.py -q`: checker messages map to codes and unknown text is ignored; every code has a hint; a corrected plan carries `corrections`, a clean one does not; codes are validated on write and rendered as fixed hints on recall.

## 10. Known Limitations and Future Work

- The message-to-code table (`_RULES`) matches wording the checkers write today. A reworded checker message silently stops being classified (no code, no hint); keep the table next to the messages when they change.
- The pitfalls are kept per goal pattern (the workflow key), so a differently worded goal does not benefit.
- Never measured against a live model: whether the hints reduce corrections is unknown.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-12 | Added; off by default |
| 1.1 | 2026-12-12 | Lessons from a replan: three more fixed codes (`step_bad_input`, `step_needed_missing`, `step_result_check`) |

## 12. References

- [memory_safety_guard.md](memory_safety_guard.md), [plan_checks.md](../01_orchestration/dag_planner/plan_checks.md)

## Measured for PAI-MEM-014 phase R1 (2027-01-02)

Scripts are the default plan language and `plan_lessons` only learns from the JSON checker, so the measurement counted script corrections first: dev tier scenarios, 2 runs each, Qwen3-32B on the local server.

- 56 corrections in about 108 runs, by code `wrong_use` 42 and `not_allowed` 36 issues.
- The most repeated single mistakes (`grep` given `tail`; a file used on the wrong device) appeared in about three goals each; most in one.
- Each was fixed inside the same request.

**Decision:** no script pitfalls, `plan_lessons` stays off. A mistake that keeps coming back is better removed from the prompt or accepted by the checker.
