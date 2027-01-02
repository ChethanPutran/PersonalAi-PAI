# Fan-out and Aggregation (`foreach`)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-006 |
| Title | `foreach` fan-out, `$item` and registered aggregators |
| Module | [01 Orchestration](../README.md) |
| Status | Phase A approved and built as part of [PAI-ORCH-034](data_dependent_plans.md) (2026-12-15); phases B to D still proposed |
| Implementation status | Phase A **built** 2026-12-15 behind `orchestration.task_foreach` (default off): `planning/foreach.py`, scheduler, planner, verifier, task-manager gate, prompt v1.3.17 (PAI-ORCH-034 section 7.5); phases B to D Not Started |
| Created / Updated | 2026-12-11 / 2027-01-02 |
| Version | 1.4 |
| Long-form design | [`task_references_design.md` section 27](task_references_design.md) (full text, 27.1 to 27.15) |
| Related | [task_output_transfer.md](task_output_transfer.md), [dependency_resolution.md](dependency_resolution.md), [ADR-0003](../../99_architecture_decisions/ADR-0003-fan-out-registered-aggregators-only.md), [ADR-0004](../../99_architecture_decisions/ADR-0004-fan-out-security-settings.md) |
| Implementation references (where it would land) | `planning/dag_scheduler.py` (`_DagRun`, launch loop, `_propagate_skips`), `planning/references.py`, `GoalDecomposer._normalize_tasks`, `PlanVerifier`, `tasks/manager.py` (`_confirm_gate`) |

## 2. Problem

A plan is written before any result exists, so "download each paper the search found, then summarise them all" cannot be one verified
plan; today it needs an agent, which is slower, costlier and not checkable up front.

## 3. Proposed design (summary)

- A task may carry `foreach: {task, path, max_items, max_concurrency}`; `{"$item": "/pointer"}` reads the current item. Children get ids `dl#0..N` and run through the same `run_one` / `TaskManager.run` path, so authorization, confirmation, audit, retry and traces are unchanged.
- Aggregation is a `$ref` with a registered `aggregate` keyword (`collect`, `concatenate`): a fixed code table, never planner code.
- Hard caps checked at plan time and at run time; failure policy `partial` by default (gaps are explicit), optional `all_or_nothing`.
- Taint passes to every child and to the aggregate; `no-ref` capability families, bound parameters and device-choosing parameters can never be fanned out.
- Phases: **A** (read-only capabilities only, caps, traces), **B** (batch approval gate `foreach.approve` for capabilities that ask first), **C** (`concatenate`, `all_or_nothing`, per-item files), **D** (admin and `/why` views).
- Flags: `orchestration.task_foreach` (default off, needs `task_references`). Caps are security settings: see [ADR-0004](../../99_architecture_decisions/ADR-0004-fan-out-security-settings.md).

## 4. Current implementation

Phase A (2026-12-15; full notes in [`task_references_design.md` section 33](task_references_design.md) and [data_dependent_plans.md 7.5](data_dependent_plans.md)):

- **Plan form.** `TaskSpec.foreach` (`ForeachSpec`: `task`, `path`, optional `max_items` / `max_concurrency`), `{"$item": "/pointer"}` as a whole parameter value, `{"$ref": {..., "aggregate": "collect"}}` (only registered aggregator). Stored with the plan (`to_dict` / `from_dict`), renamed by replans (`recovery.rename_tasks`).
- **Children are references.** Item `i` of a step `heads` is the spec `heads#i` whose `$item` values are `$ref`s to the list's producer at `<path>/i<pointer>`; so file handles (a selected listing name is a file on the listing device, checked against the listing's own names), types, 64 KiB, `ref_denied` and taint apply per child unchanged.
- **What phase A refuses** (planner with the manifest, verifier, scheduler): flag off (`foreach_disabled`); a capability outside the read-only probe allow-list (`stage_first.PROBE_CAPABILITY_IDS`), HIGH/CRITICAL static risk, `BOUND_PARAMETERS`, a no-ref family or a manifest that asks (`foreach_not_allowed`); a source that is not a list (`foreach_not_a_list`); more items than the cap (`foreach_too_many`, nothing starts, never truncated); a fan-out over a fan-out; `$item` without `foreach`; a `foreach` without `$item`; a reference to a fan-out without `aggregate` and `aggregate` on anything else; more than `foreach_max_per_plan` fan-outs; a collected list into a file / path / text parameter. A child that would still ask at run time fails closed (`foreach_needs_confirmation`, `TaskManager._confirm_gate`), never one dialog per item.
- **Run.** `DAGScheduler.run_fanout`: per-fan-out semaphore inside the run's own limit, child nodes in the live DAG view under the parent, per-child `dag.task` spans with `foreach = {parent, index, of}`, one `dag.foreach:<id>` span (`items`, `cap`, `concurrency`, `ok`, `failed`, `failed_items`). The parent's output (`ForeachResult`) lists every item in input order with its output or error and failure class; it fails only when every item failed. `collect` keeps each failed item as `{"_error": <class>}`. Cancelling the parent cancels its items; one item can be cancelled alone.
- **Caps** (ADR-0004 defaults): `security.authorization.foreach_max_items` 20, `foreach_max_concurrency` 4, `foreach_max_per_plan` 2; a plan may only lower them.

## 5. Implementation plan

| Step | Task | Status |
|---|---|---|
| A | `foreach` + `$item` + `collect`, verifier rules, caps, traces | Built 2026-12-15 (section 4) |
| B | Batch confirmation gate | Not Started |
| C | `concatenate`, `all_or_nothing`, per-item files | Not Started |
| D | Admin/causal/`/why` views | Not Started |
| prompt | `planning/goal_decomposition` new version | Built: v1.3.17 (rule shown only while `task_foreach` is on) |

## 6. Open points

Plan-level progress in the app; `dag.expanded` event and its admin events line (not built: the `dag.foreach` span carries the counts); per-item retry policy (design 27.15; children use the step's own manifest retry rules); a `collect` of an earlier STAGE's fan-out. Config values are the owner's decision (ADR-0004; the recommended defaults are what is built).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Summary document linked to the long-form design | Design docs system |
| 2026-12-15 | 1.1 | Phase A adopted by PAI-ORCH-034 | Live tier failures need fan-out over run-time lists |
| 2026-12-15 | 1.2 | Phase A built (section 4) | PAI-ORCH-034 phase 2 |
| 2027-01-01 | 1.3 | A stored plan keeps `foreach`; a fan-out that had not finished runs again as a whole on a resume | ISS-0519 |
| 2027-01-02 | 1.4 | A fan-out whose items all failed for one cause has that cause as its own failure class, so that a new plan may mend it; different causes stay unknown | ISS-0532 |
