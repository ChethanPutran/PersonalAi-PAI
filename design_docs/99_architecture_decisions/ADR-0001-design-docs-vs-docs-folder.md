# ADR-0001: `design_docs/` holds designs; `docs/` keeps operational guides and long-form designs are linked, not moved

| Field | Value |
|---|---|
| ID | ADR-0001 |
| Date | 2026-12-11 |
| Status | Superseded in part by [ADR-0005](ADR-0005-engineering-designs-live-in-design-docs.md) on 2026-12-11: the `docs/` vs `design_docs/` split stands, but the long-form designs were moved after all |
| Related modules | [01 Orchestration](../01_orchestration/README.md) |
| Evidence | Owner decision recorded in the design-docs plan; source docstrings cite `design_docs/01_orchestration/dag_planner/task_references_design.md` section numbers |

## Context
The repository already had `docs/` (guides such as `testing.md`, `test.md`, `local-development.md`, plus designs such as `task_references_design.md`). The new `design_docs/` system must not break references to them.

## Problem
Where do designs live, and what happens to existing long-form design files that source code cites by section number?

## Decision
- `design_docs/` is for designs, module documentation, ADRs, status. `docs/` keeps operational guides.
- `design_docs/01_orchestration/dag_planner/task_references_design.md` is **not moved**: source files cite its sections in docstrings and the documentation task must not modify source code. Feature documents in `design_docs/` summarise it and link to it.

## Alternatives considered
Move the file and update docstrings (rejected: edits application source); copy it (rejected: duplicates, drift).

## Consequences
Two places hold design text; the rule is: summary and status in `design_docs/`, long-form rationale where it is, linked from the feature document. If the source docstrings are ever updated, the file can move under an ADR.

## Related
[task_output_transfer.md](../01_orchestration/dag_planner/task_output_transfer.md), [design_docs README](../README.md).
