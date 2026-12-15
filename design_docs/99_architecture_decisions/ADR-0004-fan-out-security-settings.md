# ADR-0004: Fan-out limits are security settings the owner decides

| Field | Value |
|---|---|
| ID | ADR-0004 |
| Date | 2026-12-11 |
| Status | **Proposed** (the owner has not yet chosen the values; defaults are the recommended ones). 2026-12-15: the three phase A keys are built with these defaults (`foreach_max_items`, `foreach_max_concurrency`, `foreach_max_per_plan`; PAI-ORCH-034 7.5); `foreach_batch_max_risk` waits for phase B |
| Related modules | [foreach_fan_out](../01_orchestration/dag_planner/foreach_fan_out.md) |
| Evidence | `design_docs/01_orchestration/dag_planner/task_references_design.md` sections 27.7 and 27.10, and the closing paragraph of section 29 |

## Context
Fan-out multiplies one action by N, so per-task safety checks must hold per child and in total.

## Problem
Where do the caps and the highest risk that may be approved as one batch live, and who sets them?

## Decision (proposed)
They are security settings under `security.authorization`, next to `input_grant_scope`: `foreach_max_items` 20, `foreach_max_concurrency` 4, `foreach_max_per_plan` 2, `foreach_batch_max_risk` `medium` (CRITICAL and hard-denied capabilities are never batched). Enforced at plan time and at run time. Step A refuses `foreach` on any capability that asks first.

## Alternatives considered
Planner-tunable caps (rejected: a hostile page could raise them); per-child dialogs (N dialogs, no better security).

## Consequences
Config keys must match the Config schema (`pai-validate-config`). Change this ADR to Accepted, with the chosen values and date, when the owner decides.
