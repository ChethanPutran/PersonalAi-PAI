# Task Output Transfer (task references)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-005 |
| Title | Passing one task's output to a later task |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented behind `orchestrator.task_references` (default off) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Long-form design | [`task_references_design.md`](task_references_design.md) (sections cited below) |
| Related | [dependency_resolution.md](dependency_resolution.md), [foreach_fan_out.md](foreach_fan_out.md), [large_value_spilling.md](../execution_engine/large_value_spilling.md), [ADR-0002](../../99_architecture_decisions/ADR-0002-typed-dataflow-proposal-triage.md) |
| Implementation references | `planning/references.py`, `planning/taint.py`, `planning/output_shapes.py`, `planning/artifacts.py`, `planning/dag_scheduler.py` (`_resolve_task_references`), `GoalDecomposer._normalize_tasks`, `PlanVerifier._validate_references`, `tasks/values.py` (`describe_output`), `transfer/staging.py` (`FileStager`), `transfer/artifacts.py` (`ArtifactStore`) |

## 2. Summary of the design (see the long-form doc for rationale)

- Syntax: a whole top-level parameter value `{"$ref": {"task": "<id>", "path": "/json/pointer"}}` (design sec. 4, 18). Nested references are rejected. One `*` in a path projects a field of every list element (sec. 28, implemented).
- Inline kinds only: text, json, number, boolean, list, at most 64 KiB (`MAX_INLINE_BYTES`). Nothing is converted; failures give stable codes `reference_kind_unsupported`, `reference_unresolved`, `reference_too_large`, `reference_type_mismatch`, `references_disabled`.
- Resolution happens just before `TaskManager.run`, so authorization, confirmation and audit see real values (sec. 18).
- `ref_denied`: never into `shell.`, `input.`, `keyboard.`, `computer.`, `transfer.`, `agent.`, `chat.`, `schedule.`, `watch.`, bound-parameter capabilities or device-choosing parameters (with a narrow exception for server-produced files to `transfer.send`, sec. 26).
- **Taint** (`taint.py`, `orchestration.task_reference_taint`, default on): a value from an untrusted producer marks the consumer; it must ask again, once only (sec. 23).
- **Output shapes** (`output_shapes.py`): optional `outputSchema` lets a `$ref` path/type be checked at plan time; undeclared = checked at run time (sec. 24).
- **Files**: a file output becomes a handle; `FileStager` copies it between devices only after the user approved the transfer; server-made files come from `artifact.create` (sec. 21, 22, 26).
- Output descriptors (`describe_output`) go to traces: kind, size, sha256, never the value.

## 3. Implementation status

Implemented; evidence: `tests/planning/test_task_references.py`, `test_task_references_files.py`, `test_task_references_staging.py`, `test_task_taint.py`, `test_output_shapes.py`, `tests/prompts/test_goal_decomposition_task_references.py`, `tests/transfer/test_server_produced_files.py`, `tests/tasks/test_output_descriptor.py` (planning/tasks ones pass 2026-12-11; transfer tests not run in this pass).

Because the flag is off by default, the shipped planner path does not use it unless an operator enables it.

## 4. Gaps

| Gap | Where tracked |
|---|---|
| Values over 64 KiB fail | [large_value_spilling.md](../execution_engine/large_value_spilling.md), ISS-0001 |
| No `foreach` | [foreach_fan_out.md](foreach_fan_out.md) |
| No persisted output record or provenance | [execution_records_and_provenance.md](../execution_engine/execution_records_and_provenance.md) |
| Output shapes declared for few capabilities (TODO item 9) | `TODO.md` "Task data flow" |

## 5. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial summary pointing to the long-form design | Design docs system |
