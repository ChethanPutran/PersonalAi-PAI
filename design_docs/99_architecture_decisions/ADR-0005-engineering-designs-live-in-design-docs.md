# ADR-0005: Engineering designs live in `design_docs/`; `docs/` keeps only user-facing and operational guides

| Field | Value |
|---|---|
| ID | ADR-0005 |
| Date | 2026-12-11 |
| Status | Accepted (instruction from the project owner, 2026-12-11); supersedes part of [ADR-0001](ADR-0001-design-docs-vs-docs-folder.md) |
| Related modules | [01 Orchestration](../01_orchestration/README.md), [04 Communication](../04_communication/README.md), [10 LLM and voice](../10_llm_and_voice/README.md), [11 Agents and automation](../11_agents_and_automation/README.md), [00 Foundation](../00_project_foundation/README.md) |
| Evidence | Owner instruction of 2026-12-11; inventory of `docs/` (19 files) |

## Context
ADR-0001 kept `docs/task-references-design.md` in `docs/` because source docstrings cite its section numbers and source code must not be edited by the documentation work. Other engineering designs also sat in `docs/` next to guides.

## Problem
Two places held design text, so a reader could not tell where the authoritative design was.

## Decision
- `docs/` keeps installation, setup, deployment, configuration, contribution, testing, operator and troubleshooting guides.
- Every engineering document (design, specification, plan, decision, data flow) lives under the matching `design_docs/<module>/` directory, with a Document ID, a parent module and an INDEX entry.
- A document that duplicates one that already exists elsewhere is deleted and the more complete copy kept (`docs/computer_control.md` was an older copy of `src/pai/agent/COMPUTER_CONTROL.md`, which stays in the source tree next to the code that uses it).
- Moves rewrite Markdown links and prose mentions in documentation. Source code, plugin artifacts (released versions are immutable) and prompt metadata are not edited.

Moves made on 2026-12-11: `task-references-design` -> `01_orchestration/dag_planner/task_references_design.md`; `dag_task_output_design` -> `.../typed_dataflow_proposal.md`; `shell-script-planner-design` -> `.../shell_script_planner_design.md`; `channels-design`, `channels-todo` -> `04_communication/channels_design.md`, `channels_todo.md`; `camera-awareness-plan` -> `10_llm_and_voice/camera_awareness_plan.md`; `capability-gap-todo` -> `00_project_foundation/capability_map_status.md`; `routines-handoff-integrations-intelligence-plan` -> `11_agents_and_automation/routines_handoff_integrations_plan.md`.

## Structure of `docs/` (added 2026-12-11)
`docs/` is organised as `getting_started/`, `installation/`, `user_guides/`, `developer_guides/`, `api_reference/` and `troubleshooting/`, indexed by `docs/README.md`. Ambiguous placements: `local-development` (getting started vs developer guide), `cloud-infa-integration` (user guide vs installation), `test` (API reference vs developer guide). `troubleshooting/` has only an index of the troubleshooting sections inside other guides.

## Alternatives considered
Leave the files and link them (ADR-0001: kept source citations valid). Leave a redirect stub at each old path (rejected: it keeps design files in `docs/`).

## Consequences
Source comments and docstrings, released plugin sources and `prompts/planning/goal_decomposition/_meta.yaml` still name the old `docs/` paths. They are comments, not behaviour, but they are stale until someone edits them; they are listed in [ISSUES.md](../ISSUES.md) (ISS-0120). Section numbers of `task_references_design.md` are unchanged, so "section 18" still means the same text.
