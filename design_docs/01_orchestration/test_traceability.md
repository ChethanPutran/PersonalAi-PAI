# Orchestration Test Traceability

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-014 |
| Title | Feature to test matrix for module 01 and the behaviours no test covers |
| Module | [01 Orchestration](README.md) |
| Status | Approved (audit record) |
| Implementation status | n/a (traceability) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [deep_audit_findings.md](deep_audit_findings.md), [README.md](README.md) |

How this was built: test names read from the files listed; every file below was **run on 2026-12-11** unless marked (not run). Results: `tests/orchestration tests/planning tests/tasks tests/scheduler` = **730 passed, 32 deselected**; the five integration files = **26 passed**. A behaviour is "covered" only when a named test asserts it; "partial" means a test touches it without asserting the rule; "none" means no test found (searched `tests/` by symbol and behaviour). Paths are under `tests/`.

## 2. Matrix

### PAI-ORCH-001 request pipeline ([request_pipeline.md](request_pipeline.md))

| Behaviour | Tests | Coverage |
|---|---|---|
| Slash commands bypass planner; unknown command message; data commands go through `execute_action` | `orchestration/test_slash_commands.py` (17) | covered |
| Pending question (`chat.ask`) resumes the original goal; failed run remembered for a short correction | `orchestration/test_pending_question.py` (12); `chat/test_direct_reply_and_ask.py` | covered |
| Fast route: rules, classifier timeout, doubt = ACT, `chat_only_plan` | `orchestration/test_fast_route.py` (8) | covered |
| Goal-level idempotency (owner/joiner/replay/TTL/scope/bad key) | `orchestration/test_idempotency.py` (15) | covered |
| `execute_action` joins an existing task with the same key | `orchestration/test_idempotency.py::test_execute_action_twice_with_same_request_runs_once`, `test_action_key_is_stable_across_param_order_and_distinct_otherwise` | covered |
| Reply prompt fitting of tool results | `orchestration/test_result_block.py` (4) | covered |
| Streaming sanitised reply, SSE | `chat/test_chat_streaming.py` | covered (file not run here) |
| `_explain_failures` (user_message/hint per failed step) | `tasks/test_user_errors.py` | partial (explain_error unit, not the orchestrator method) |
| `_execute_plan`: tool tasks first, chat task last, status from failures, DAG exception turned into failed results | none direct | **none** |
| `_run` end to end: device snapshot, state snapshot, interaction persisted, memory write fire-and-forget | `orchestration/test_state_snapshot.py` (snapshot unit only); `leaks/` (not run) | **partial** |
| `execute_action` authorizes plugin capabilities and applies approval | `consent/test_agent_tools_grant.py` (not run) | partial |
| `execute_action` gate for built-ins that ask first (`confirming_builtins`) | none: `consent/test_builtin_confirmation.py` covers only `TaskManager.run` | **none (defect F1)** |
| Cost attribution `CostTracker.current_user` set by `run` | `llm/test_usage_limit.py` (not run) | partial |
| `ContextManager` session caps / eviction | `leaks/test_memory_growth.py` (not run) | partial |

### PAI-ORCH-002 capability routing ([capability_routing.md](capability_routing.md))

| Behaviour | Tests | Coverage |
|---|---|---|
| `_executor_for`: built-in vs device vs server device | `orchestration/test_executor_for.py` (1), `test_builtin_routing.py` (3) | covered |
| Built-in families registered once, prefix refusal, snapshot | `orchestration/test_builtin_plugins.py` (6), `test_builtin_quality.py` (3) | covered |
| User-switched families offered only when enabled | `orchestration/test_builtin_plugin_gating.py` (2); `plugins/test_device_permissions.py` (not run) | covered |
| Router decision record for traces; output-shape conflict | `orchestration/test_router_decision_record.py` (4), `test_router_output_shape_conflict.py` (2) | covered |
| Permission-not-allowed-on-device diagnosis | `plugins/test_device_permissions.py` (not run) | partial |
| Device ranking (preferred, score, device id) and index invalidation | indirect only | **partial** |
| `DeviceSelector.select` | only as a fake in `integration/rig.py` | **none** (defect F25) |
| `CapabilityResolver.resolve`, `get_status` | only faked | **none** (defect F26) |

### PAI-ORCH-003 plan model and verification ([dag_planner/task_graph_design.md](dag_planner/task_graph_design.md))

| Behaviour | Tests | Coverage |
|---|---|---|
| Decomposer normalizes tasks, reads timeout/retryable/type from manifest not the model, clarification | `planning/test_decomposer_manifest_and_clarify.py` (13), `tasks/test_retryable_optout.py::test_decomposer_reads_retryable_from_manifest_not_from_llm_output` | covered |
| Structured parameter coercion | `planning/test_structured_params.py` (5) | covered |
| Verifier: duplicate ids, unknown deps, cycles, references, capability routability | `planning/test_task_references.py`, `test_task_references_files.py`, `test_plan_coverage.py`, `test_device_choice_and_replan.py` | covered for references and coverage; **partial** for duplicates/cycles (asserted only through reference tests) |
| Coverage check (goal asks for a kind of step) | `planning/test_plan_coverage.py` (21) | covered |
| Device choice, `DeviceCannotDo`, re-plan | `planning/test_device_choice_and_replan.py` (30), `test_device_hint.py` (4) | covered |
| Capability retrieval (keywords, llm, hybrid, widen, full re-plan) | `planning/test_capability_select.py` (19), `test_llm_capability_select.py` (8) | covered |
| Prompt contract | `prompts/test_goal_decomposition_prompt.py` (not run) | covered |
| Plan-time shell whitelist (`_check_precondition`) | none | **none (defect F7)** |
| `TaskSpec`/`Plan` `to_dict`/`from_dict` round trip | none | **none** (ISS-0007) |
| `requires_confirmation` filled on the planner path | none | **none** (it is not implemented: F27) |

### PAI-ORCH-004 DAG execution ([dag_planner/dependency_resolution.md](dag_planner/dependency_resolution.md))

| Behaviour | Tests | Coverage |
|---|---|---|
| Parallel independent tasks, chain order, own-deps start, concurrency cap | `planning/test_dag_scheduler.py` (10) | covered |
| Failed dependency skips dependants, others run; one exception does not abort | same file | covered |
| `wait=False`; cycle rejected; events with session; capability on every result | same file | covered |
| Stop running model calls when a sibling fails | `planning/test_dag_cancel_llm_on_failure.py` (4) | covered |
| DAG over device with realtime events; device failure skips dependent | `integration/test_device_dag_flow.py` (3) | covered |
| Kill one node, cancel pending node skips only its dependants | `integration/test_e2e_task_types.py` (4) | covered |
| `kill_run`, snapshots, interrupted-run overlay | `admin/test_dag_snapshots.py` (not run) | partial |
| Duplicate ids inside `execute()`, overlapping `execute()` with one request id | none | **none** (F13) |
| Unknown dependency at the scheduler | none | **none** |

### PAI-ORCH-005 task references, taint, shapes, files ([dag_planner/task_output_transfer.md](dag_planner/task_output_transfer.md))

| Behaviour | Tests | Coverage |
|---|---|---|
| Ref parsing, `find_refs` top level only, pointers, `*` projection, size/type/kind refusals, trace masking | `planning/test_task_references.py` (30) | covered |
| Implied dependencies, `references_disabled`, schedule `$ref` refusal | same file | covered |
| `ref_denied` families and parameters | same file `test_control_capabilities_and_destination_parameters_never_take_references` | covered for lowercase names only (F4) |
| Taint marking, chain, switch, approval re-ask, once-only dialog | `planning/test_task_taint.py` (13) | covered |
| File handles, listing entries, staging | `planning/test_task_references_files.py` (14), `test_task_references_staging.py` (7) | covered |
| Output shapes | `planning/test_output_shapes.py` (19) | covered |
| Server-produced files and `server_file_to_transfer` | `transfer/test_server_produced_files.py` (not run) | covered (not run here) |
| Taint + pre-approval on the in-memory store | none (the existing test uses a store double) | **none** (F3) |
| Refs nested deeper than 8, non-ASCII pointer digits | none | **none** (F5, F6) |

### PAI-ORCH-007 task lifecycle ([execution_engine/task_lifecycle.md](execution_engine/task_lifecycle.md))

| Behaviour | Tests | Coverage |
|---|---|---|
| Same key = one execution; transient retry with same key; budget exhausted announces failure once; user retry; auth failures never retried | `integration/test_retry_idempotency_recovery.py` (7) | covered |
| Graceful shutdown and crash recovery; finished tasks never re-run | same file; `integration/test_recovery_repository.py` (2) | covered |
| Non-retryable in flight is failed, unsent one re-queued | `tasks/test_retryable_optout.py` (8) | covered |
| Retry event order, backoff cancel, pause during backoff | `integration/test_retry_visibility.py` (7) | covered |
| Pause/resume/cancel with device acks, `cancel_outcome` acked/abandoned, refusals as 409 | `integration/test_task_controls.py` (7) | covered |
| Non-retryable failure classification | `tasks/test_nonretryable_failures.py` (5) | covered |
| Confirmation gate trace (pre-approval, grant, wait, cancel) | `tasks/test_confirm_trace.py` (5) | covered |
| Authorization persisted before a store round trip | `tasks/test_apply_authorization_persists.py` | covered |
| Legacy rows, push completion, undelivered failure, output descriptor, task trace id | `tasks/test_legacy_task_rows.py`, `test_complete_via_push.py`, `test_task_fail_undelivered.py`, `test_output_descriptor.py`, `test_task_trace_id.py` | covered |
| Task timeout (`_run_pausable`, paused time not counted) | only indirectly (`integration/rig.py`) | **none direct** |
| Timeout / caller cancel tells the device | none | **none (defect F10)** |
| Concurrent `run()` with the same key | none | **none (defect F8)** |
| Same key, different content | none | **none** (F9) |
| Retry of a confirmed task | none | **none** (F11) |

### PAI-ORCH-010 scheduler ([task_scheduler/scheduled_actions.md](task_scheduler/scheduled_actions.md))

| Behaviour | Tests | Coverage |
|---|---|---|
| Validation: capability, device ownership, schema, timing, cron, sub-minute, shell never, schedule/task prefixes, naive `fire_at` | `scheduler/test_validation.py` (20) | covered |
| Dry-run authorization (no audit, no token; scheduled origin needs approval) | `scheduler/test_authorize_dry_run.py` (3) | covered |
| Firing: free action, failure recorded, consent states (never, expired, binding changed), critical blocked, offline device, server actions, vanished capability, reminder path, own trace | `scheduler/test_firing.py` (16), `test_firing_e2e.py` (4), `test_scheduler_fire.py` | covered |
| Misfire: grace, catch-up once/none/all, replay cap, device offline during replay, month-long outage, one-shot | `scheduler/test_misfire.py` (14) | covered |
| Standing consent grant/revoke/edit | `scheduler/test_chat_path.py` (13), `test_api.py` (13), `test_firing.py` | covered |
| Interval cadence over time (drift) | none | **none** (F18) |
| DST (spring forward, fall back) | none | **none** (F19) |
| Reminder limits (6-field cron, 10 s floor, replay burst) | none | **none** (F20) |
| Scheduled built-in that asks first | none | **none** (F2) |
| Crash between job start and commit (refire), `_last_undeliverable` reset | none | **none** (F21, F22) |

Proposal documents ([foreach_fan_out.md](dag_planner/foreach_fan_out.md), [execution_records_and_provenance.md](execution_engine/execution_records_and_provenance.md), [large_value_spilling.md](execution_engine/large_value_spilling.md)) have no implementation and no tests by design; the current behaviour they replace (`reference_too_large`, key `request_id:spec_id`, `ArtifactStore.start` wiping `art_*`) is asserted by `test_resolve_refuses_what_cannot_be_passed` only for the size error.

## 3. Behaviours with no test (priority order)

1. `execute_action` approval gate for built-ins that ask first (F1).
2. Timeout and caller cancellation reach the device (F10).
3. Concurrent `run()` with one idempotency key; key vs content (F8, F9).
4. `_execute_plan` ordering and failure shaping.
5. Plan-time precondition (F7) and the `TaskSpec` round trip (ISS-0007).
6. Scheduler: cadence, DST, reminder limits, scheduled built-ins (F2, F18-F20).
7. `DeviceSelector`, `CapabilityResolver`, ranking and index invalidation.
8. Taint with `pre_approved` on the in-memory store (F3); deep refs and non-ASCII pointer tokens (F5, F6).

## 4. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial matrix | Deep audit second pass |
