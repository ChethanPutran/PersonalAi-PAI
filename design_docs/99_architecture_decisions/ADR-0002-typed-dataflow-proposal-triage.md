# ADR-0002: Take only part of the typed-dataflow proposal

| Field | Value |
|---|---|
| ID | ADR-0002 |
| Date | 2026-12-11 |
| Status | Accepted |
| Related modules | [01 Orchestration](../01_orchestration/README.md) |
| Evidence | [`design_docs/01_orchestration/dag_planner/task_references_design.md` section 29](../01_orchestration/dag_planner/task_references_design.md) (decision table with a reason per item); proposal in [`typed_dataflow_proposal.md`](../01_orchestration/dag_planner/typed_dataflow_proposal.md) |

## Context
A proposal ("Typed Dataflow and Artifact Management System", status Proposed) described a Data Resolver, Artifact Manager, typed contracts, output manifests, fan-out, provenance and a 5-phase roadmap. The system already had `$ref`, taint, files and `*` projection.

## Problem
Which parts of the proposal fill real gaps, and which duplicate or endanger what exists?

## Decision (summary; the table in section 29 is authoritative)
- **Accepted**: per-attempt execution ids, fan-out (adapted), provenance, a light stored output record, spilling large values to the `ArtifactStore`.
- **Adapted**: optional (not mandatory) `outputSchema`; JSON Pointer plus one `*` instead of JSONPath.
- **Rejected**: `input_bindings` block, staged transactional publishing and 12-state machine, custom aggregators, transform registry (v1), S3/other artifact backends, automatic unprompted cross-device transfer, the separate service tree, 11 new tables, `stream_reference`.
- **Deferred**: conditional execution (`run_if`).

## Alternatives considered
Adopt the proposal wholesale (rejected: would rewrite `TaskManager`, lacks taint/approval binding/remote switches).

## Consequences
Remaining work is tracked as designs: [execution_records_and_provenance](../01_orchestration/execution_engine/execution_records_and_provenance.md), [large_value_spilling](../01_orchestration/execution_engine/large_value_spilling.md), [foreach_fan_out](../01_orchestration/dag_planner/foreach_fan_out.md). The rejected items should not be reopened without new facts.
