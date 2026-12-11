# ADR-0003: Fan-out aggregation uses registered aggregators only

| Field | Value |
|---|---|
| ID | ADR-0003 |
| Date | 2026-12-11 |
| Status | Accepted as design direction (feature itself Not Started) |
| Related modules | [foreach_fan_out](../01_orchestration/dag_planner/foreach_fan_out.md) |
| Evidence | `design_docs/01_orchestration/dag_planner/task_references_design.md` sections 27.3, 27.13, 29 |

## Context
Fan-out needs a way to combine many child results into one value for a later task.

## Problem
How expressive may the combination be without letting planner output become executable logic in the data path?

## Decision
Only fixed, code-registered aggregators (`collect`, `concatenate`) selected by keyword. Planner-written aggregators are rejected.

## Alternatives considered
Planner-written map/aggregate expressions and full JSONPath (rejected: an expression language the verifier cannot prove; injection risk); N copies of the task emitted by the planner (needs N at plan time); one agent per item (heavy, unverifiable).

## Consequences
Verifier can prove a plan statically; new aggregators need a code change and review.
