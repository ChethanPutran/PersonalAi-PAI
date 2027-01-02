# 01 Orchestration

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11, deep pass (line-level read of orchestrator, planning, tasks, scheduler; 730 passed + 26 integration passed; adversarial and concurrency reproductions, see [deep_audit_findings.md](deep_audit_findings.md)) |

## Responsibilities

Turns a natural-language goal into a verified plan (a DAG of `TaskSpec`s), decides where each task runs, runs the DAG, and
tracks every task through its lifecycle. Also owns scheduled (unattended) execution and the chat front door (slash commands,
fast route, streaming replies).

It does **not** run capabilities itself: that is [executors](../06_executors/README.md) and the device agent.
Authorization lives in security; this module calls it.

## Packages

| Package | Role |
|---|---|
| `src/pai/orchestration/` | `TaskOrchestrator` (the hub), `CapabilityRouter`, `DeviceSelector`, fast route, slash commands, built-in capability families |
| `src/pai/planning/` | `GoalDecomposer`, `Planner`, `PlanVerifier`, `DAGScheduler`, task references, taint, output shapes, capability retrieval |
| `src/pai/tasks/` | `TaskManager`, `TaskLifecycle`, task models, `TaskStore`, output descriptors |
| `src/pai/scheduler/` | `SchedulerService` (cron/interval/one-shot), `ScheduleValidator`, standing consent |

## Documents

| Document | Scope | Design status | Implementation |
|---|---|---|---|
| [request_pipeline.md](request_pipeline.md) | `TaskOrchestrator` run path, fast route, commands, idempotency, streaming | Approved (as built) | Implemented; partially Verified; High defect F1 |
| [orchestrator_split.md](orchestrator_split.md) | Moving whole responsibilities out of `TaskOrchestrator`, one small change at a time (PAI-ORCH-037) | Approved | Done (7 steps) |
| [speculative_planning.md](speculative_planning.md) | Plan while the fast router's classifier runs (PAI-ORCH-036) | Approved | Implemented (`orchestration.speculative_planning`, on) |
| [capability_routing.md](capability_routing.md) | `CapabilityRouter`, `DeviceSelector`, executor choice | Approved (as built) | Implemented; partially Verified |
| [resource_aware_routing.md](resource_aware_routing.md) | Shadow-mode scorer: what device the reported resources would pick, recorded beside the real choice | Approved | Shadow only (routing unchanged) |
| [dag_planner/task_graph_design.md](dag_planner/task_graph_design.md) | Decomposer, planner, verifier, coverage, capability retrieval | Approved (as built) | Implemented; Verified (decomposer, verifier); defects F7, F27 |
| [dag_planner/dependency_resolution.md](dag_planner/dependency_resolution.md) | `DAGScheduler` ordering, skipping, cancel/kill | Approved (as built) | Implemented; Verified |
| [dag_planner/task_output_transfer.md](dag_planner/task_output_transfer.md) | `$ref`, taint, output shapes, file staging, `*` projection | Approved | Implemented (flag default off); Verified |
| [dag_planner/foreach_fan_out.md](dag_planner/foreach_fan_out.md) | `foreach` fan-out and aggregation | Proposed | Not Started |
| [execution_engine/task_lifecycle.md](execution_engine/task_lifecycle.md) | `TaskManager`, statuses, retry, recovery | Approved (as built) | Implemented; Verified (retry, recovery, controls); defects F8-F12 |
| [execution_engine/execution_records_and_provenance.md](execution_engine/execution_records_and_provenance.md) | Attempt ids, stored output record, queryable provenance | Proposed | Not Started |
| [execution_engine/large_value_spilling.md](execution_engine/large_value_spilling.md) | Values over 64 KiB go to the `ArtifactStore` | Proposed | Not Started |
| [dag_planner/plan_checks.md](dag_planner/plan_checks.md) | Deterministic checks on the model's plan (devices, notify limit, redundant listing, file parameters) and the single targeted retry | Approved (as built) | Implemented |
| [dag_planner/staged_planning.md](dag_planner/staged_planning.md) | Plan, run, then plan the rest from the real results (`plan.continue`), tainted when untrusted | Approved | Implemented, used where `auto` picks it (the default since 2027-01-02) |
| [dag_planner/planning_strategies.md](dag_planner/planning_strategies.md) | Selectable planning strategies (`single_shot`, `staged`, `hierarchical`, `auto`) switchable from Settings and comparable on the live tiers | Approved | Phase 1 implemented; hierarchical and auto not started |
| [dag_planner/explore_then_act.md](dag_planner/explore_then_act.md) | A short read-only loop finds the facts, then one checked plan acts on them; used after a reading step failed (PAI-ORCH-038) | Approved | Partial |
| [execution_engine/intelligent_executor.md](execution_engine/intelligent_executor.md) | The executor corrects a failed step while the plan runs; requests that depend on unknown facts look first (PAI-ORCH-039) | Draft | Phases 0 to 2 done, step repair off |
| [assistant_direction.md](assistant_direction.md) | Direction: one loop (notice, understand, decide, act, check, learn) in four stages (PAI-ORCH-040) | Draft | In progress |
| [dag_planner/tool_search.md](dag_planner/tool_search.md) | The planner finds a tool it was not shown, before it says "I can't" (PAI-ORCH-041) | Draft | Not started |
| [dag_planner/script_plans.md](dag_planner/script_plans.md) | The model writes a short Python script, PAI compiles it to the task DAG: overview, decisions, phases (PAI-ORCH-042) | Draft | In progress (P1 to P9 built, the default since 2027-01-02; P10 open) |
| [dag_planner/script_language.md](dag_planner/script_language.md) | Which Python a script may use, and the interpreter that works out its values (PAI-ORCH-043) | Draft | Implemented (P1) |
| [dag_planner/script_compiler.md](dag_planner/script_compiler.md) | Tool catalogue, prompt, compiling to tasks, running, going on after a failure (PAI-ORCH-044) | Draft | Implemented (P2 to P6) |
| [dag_planner/script_approvals_and_schedules.md](dag_planner/script_approvals_and_schedules.md) | One question for many steps, scripts on a schedule, `this_device` (PAI-ORCH-045) | Draft | Complete (P4, P5, P7, P8 built; only `script_group_approvals` is off by default) |
| [dag_planner/script_takeover.md](dag_planner/script_takeover.md) | How scripts and the assistant stages fit together, when scripts become the default, what is removed (PAI-ORCH-046) | Draft | In progress (scripts are the default; P10 open) |
| [large_data.md](large_data.md) | Files and results of any size: on the device, between steps, to the model; where results go (PAI-ORCH-047) | Approved | In progress (steps 1 to 3 and part 1 of step 4 built) |
| [dag_planner/plan_tiers_live.md](dag_planner/plan_tiers_live.md) | 64 graded live goals (tiers 0, B, C), fake executors, runner and the measured planner baseline | Approved | Implemented (live model) |
| [dag_planner/replan_on_failure.md](dag_planner/replan_on_failure.md) | Replace the failed part of a plan, keep what worked (`replan_on_failure`) | Approved | Implemented, on by default since 2027-01-02 |
| [dag_planner/cancel_request.md](dag_planner/cancel_request.md) | Cancel a whole running request: pending never start, running stop, nothing further is planned | Approved | Implemented |
| [dag_planner/invented_capability_ids.md](dag_planner/invented_capability_ids.md) | Nearest-id feedback and schema-constrained capability ids when the model invents one | Approved | Implemented (constraint flag off) |
| [dag_planner/data_dependent_plans.md](dag_planner/data_dependent_plans.md) | `data.select`, `text.format`, `foreach` phase A, structured list outputs, staged before asking, planner rules moved into code | Approved | Phase 1 built |
| [dag_planner/goal_checks.md](dag_planner/goal_checks.md) | Requirement checklist before running, outcome check after running, "try again" reruns the same plan when the plan was not at fault | Approved | Phases A (outcome check) and B (try again) built; C, D not started |
| [dag_planner/resource_locking.md](dag_planner/resource_locking.md) | Order parallel steps that touch the same file (resource keys from the manifest, implicit edges) | Approved | Implemented (flag off) |
| [skills.md](skills.md) | Skills: step-by-step procedures run in order through the hierarchical engine, and guides offered to the planner; editor, checkpoints, no authority | Accepted | Phases 1 and 2 built |
| [execution_engine/failure_classification.md](execution_engine/failure_classification.md) | Failure class, recovery action and retry decision (`classify_failure`) | Approved | Implemented |
| [execution_engine/plan_persistence.md](execution_engine/plan_persistence.md) | The `plans` table, interrupted-plan sweep and `GET /plans` | Approved | Implemented |
| [execution_engine/durable_state.md](execution_engine/durable_state.md) | What survives a restart: durable event log, persisted artifacts, automatic resume | Proposed | Not Started |
| [execution_engine/task_verification.md](execution_engine/task_verification.md) | Manifest postconditions, `sideEffects`, result checks after success | Approved | Implemented |
| [dag_planner/task_references_design.md](dag_planner/task_references_design.md) | Long-form design of references, taint, shapes, files, `foreach`, decision record (moved from `docs/`) | Approved (phases 0-3), `foreach` Proposed | Implemented (flag off) / `foreach` Not Started |
| [dag_planner/typed_dataflow_proposal.md](dag_planner/typed_dataflow_proposal.md) | The typed-dataflow proposal compared in ADR-0002 (moved from `docs/`) | Partially accepted | Not Started (accepted parts only) |
| [dag_planner/shell_script_planner_design.md](dag_planner/shell_script_planner_design.md) | Shell-style script planner (future work, moved from `docs/`) | Superseded by PAI-ORCH-042 | Not Started |
| [task_scheduler/scheduled_actions.md](task_scheduler/scheduled_actions.md) | Schedules, validation, standing consent | Approved (as built) | Implemented; Verified (validation, consent, misfire, firing); defects F2, F18-F24 |
| [deep_audit_findings.md](deep_audit_findings.md) | Deep audit: 30 findings with reproductions, ISS re-checks, bypass attempts | Approved (audit record) | n/a |
| [test_traceability.md](test_traceability.md) | Feature to test matrix, untested behaviours | Approved (audit record) | n/a |

Long-form designs now living in this module (moved from `docs/` on 2026-12-11, see [ADR-0005](../99_architecture_decisions/ADR-0005-engineering-designs-live-in-design-docs.md)); source docstrings that still cite the old `docs/` paths are listed in [ISSUES.md](../ISSUES.md):
[`task_references_design.md`](dag_planner/task_references_design.md) and the compared proposal
[`typed_dataflow_proposal.md`](dag_planner/typed_dataflow_proposal.md).

## Related ADRs

[ADR-0001](../99_architecture_decisions/ADR-0001-design-docs-vs-docs-folder.md),
[ADR-0002](../99_architecture_decisions/ADR-0002-typed-dataflow-proposal-triage.md),
[ADR-0003](../99_architecture_decisions/ADR-0003-fan-out-registered-aggregators-only.md),
[ADR-0004](../99_architecture_decisions/ADR-0004-fan-out-security-settings.md).

## Cross-module dependencies

Security (authorization, consent, taint rules), plugins (capability manifests), devices (selection, switches), executors,
memory (recall for prompts), LLM router, observability (traces, `pai.causal` reads them).

## Known gaps (module level)

- Task data flow work remaining: fan-out, per-attempt ids, output records, spilling, provenance (all Proposed; see above).
- Plans are written as scripts by default, with JSON as the fallback, and `task_references` is on (both since 2027-01-02). `capability_retrieval` is off by default.
- `orchestrator.py` is 1710 lines and `tasks/manager.py` 1497: large files, no design doc breaks them down yet (technical debt).
- Deep audit (2026-12-11) findings: [deep_audit_findings.md](deep_audit_findings.md). Highest: built-ins that ask first run without approval through `execute_action` (F1); timeouts and cancellation do not stop device work (F10); idempotency join is not atomic (F8).
- Still not audited: `status_bridge.py`, `state_snapshot.py` internals, built-in families under `orchestration/builtins/`, device-side behaviour (see the deep audit section 6).
