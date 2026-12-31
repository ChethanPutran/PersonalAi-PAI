# ADR-0006: Plan scripts run in an interpreter of our own

| Field | Value |
|---|---|
| ID | ADR-0006 |
| Date | 2026-12-31 |
| Status | Proposed. The owner chose the interpreter on 2026-12-31; accepted together with PAI-ORCH-042 |
| Related modules | [script_plans](../01_orchestration/dag_planner/script_plans.md), [script_language](../01_orchestration/dag_planner/script_language.md) |
| Evidence | PAI-ORCH-043 (language, limits, attacks), PAI-ORCH-042 sections 6 and 9.1; `orchestration/builtins/calc.py` |

## Context
[ADR-0003](ADR-0003-fan-out-registered-aggregators-only.md) allows only registered functions to combine results, so that planner output never becomes logic in the data path. Script plans
(PAI-ORCH-042) let the model write short Python, including filters, sums and text built from results.

## Problem
How can a plan compute with results without giving model output the power to run code?

## Decision
The script is parsed with `ast` and walked by a small interpreter that knows only a fixed list of syntax, functions and methods, with hard limits. Tools and devices are fixed before anything runs;
a computed value can only fill a parameter and passes the same checks, taint and approval as a `$ref`.

For script plans this replaces the rule of ADR-0003 that a plan may not contain its own expressions. ADR-0003 stays in force for JSON plans.

## Alternatives considered
Real Python in a sandbox (rejected: a hole in the sandbox reaches the server, and everything is allowed unless it is blocked); more registered functions such as `data.select` (rejected as the only way: each new need is a new
function and a longer prompt); calling a model for each computation (slow, costly, wrong sums).

## Consequences
PAI owns a small language and has to maintain it. The verifier can still prove which tools run, where and in which order, but not which values result; those are checked when they are known. Every addition to the list
is a security review.

## Related modules and documents
[ADR-0004](ADR-0004-fan-out-security-settings.md) (loop limits), [task_references_design](../01_orchestration/dag_planner/task_references_design.md) (taint, `$ref` rules).
