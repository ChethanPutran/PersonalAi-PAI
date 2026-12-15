# Fan-out and Aggregation (`foreach`)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-006 |
| Title | `foreach` fan-out, `$item` and registered aggregators |
| Module | [01 Orchestration](../README.md) |
| Status | Phase A approved for build as part of [PAI-ORCH-034](data_dependent_plans.md) (2026-12-15); phases B to D still proposed |
| Implementation status | **Not Started** (no `foreach` in `src/pai`; verified with a grep on 2026-12-11) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.1 |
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

None. Related existing pieces: references and `*` projection ([task_output_transfer.md](task_output_transfer.md)); `_DagRun.nodes` is filled once by `init_nodes`, so children need new node snapshots (design 27.4).

## 5. Implementation plan

| Step | Task | Status |
|---|---|---|
| A | `foreach` + `$item` + `collect`, verifier rules, caps, traces | Not Started |
| B | Batch confirmation gate | Not Started |
| C | `concatenate`, `all_or_nothing`, per-item files | Not Started |
| D | Admin/causal/`/why` views | Not Started |
| prompt | `planning/goal_decomposition` new version | Not Started |

## 6. Open points

Plan-level progress in the app; `dag.expanded` line in the admin events summary; per-item retry policy (design 27.15). Config values are the owner's decision (ADR-0004).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Summary document linked to the long-form design | Design docs system |
| 2026-12-15 | 1.1 | Phase A adopted by PAI-ORCH-034 | Live tier failures need fan-out over run-time lists |
