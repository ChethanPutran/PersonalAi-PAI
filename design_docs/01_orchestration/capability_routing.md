# Capability Routing

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-002 |
| Title | Capability routing and device selection |
| Module | [01 Orchestration](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented; partially Verified; two small defects (F25, F26) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.4 |
| Related | [request_pipeline.md](request_pipeline.md); plugin system and device management modules (not yet written) |
| Implementation references | `src/pai/orchestration/capability_router.py` (`CapabilityRouter`, `CapabilityTarget`, `_build_index`, `_executor_for`, `_diagnose`), `capability_resolver.py`, `device_selector.py`, `builtin_plugins.py`, `builtin_plugin_list.py` |

## 2. Problem

A `TaskSpec.capability` is only a name. Something must decide which plugin provides it, whether the user may use it, which of
the user's devices can run it right now, and explain plainly when none can.

## 3. Current implementation

- `CapabilityRouter` (a `Manager`) keeps a per-user live **index** `capability -> [CapabilityTarget]`, rebuilt by `_build_index` and invalidated on change events (`invalidate`, `register_change_listener`).
- `resolve(...)` picks a target; `_diagnose` explains a failure (no plugin, plugin not enabled, device offline, remote switch off, permission not allowed on device).
- `_executor_for(plugin)`: a built-in plugin (`builtin=True`) -> server executor; a plugin with a downloadable artifact (`packageUrl`) -> device executor, whatever its `runtime.kind`; `runtime.kind: server` means a server-type device. The backend never imports a plugin artifact. This matches CLAUDE.md.
- Device scoring: `_score` / `DeviceSelector` (a shadow-mode scorer on reported resources runs beside it and only records: [resource_aware_routing.md](resource_aware_routing.md)); device-reported permissions are advisory (`not_allowed_on_device`); the device re-checks.
- User-switched built-in families (`agent`, `web_search`, `notes`, `maps`, `documents`) are only offered to users who enabled them (`_user_enabled_plugin_ids`, `requires_user_enable`).
- Built-in families are declared as `BuiltinPlugin` objects (`builtin_plugins.py`), listed in `builtin_plugin_list.py` and registered by one `install` call in `app_context.py`.
- Router decisions are recorded for the trace (`_decision_record`) and read by `pai.causal` replay.

## 4. Implementation status

Implemented. Evidence: `tests/orchestration/test_executor_for.py`, `test_builtin_routing.py`, `test_builtin_plugins.py`, `test_builtin_plugin_gating.py`, `test_router_decision_record.py`, `test_router_output_shape_conflict.py`, `test_builtin_quality.py` pass (2026-12-11).

## 5. Known limitations

- `capability_router.py` is 985 lines mixing indexing, scoring and diagnosis.
- `capability_resolver.py` and `device_selector.py` were read line by line in the deep audit; they have no direct tests and two small defects (below).
- Permission awareness is only as complete as device reports: only Linux reports per-plugin permissions today (CLAUDE.md).
- Fixed 2026-12-20 (ISS-0393): `describe_capabilities_with_schema` listed switched-off built-in plugins to the planner (see Change history 1.3).

## Deep audit 2026-12-11

Router read: `resolve` sorts by `(preferred device first, -score, device_id)` and `DeviceSelector` takes `targets[0]`; `_executor_for`, gating of user-switched families, decision record and output-shape conflict are asserted by the named tests (pass). **Not tested**: `DeviceSelector` and `CapabilityResolver` (faked everywhere), ranking and index invalidation (indirect only).

Defects found: `DeviceSelector.select(targets=[])` mutable default makes the "ask the router" fallback dead (F25); `CapabilityResolver.get_status` returns un-awaited coroutines (F26). The decomposer reads `precondition` and `metadata` under names the router does not use, so the plan-time shell whitelist never runs (F7, ISS-0029): the index entry has `precondition` beside `parameters` and `plugin_metadata`.

Full list with reproductions: [deep_audit_findings.md](deep_audit_findings.md); test mapping: [test_traceability.md](test_traceability.md).

## 6. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-11 | 1.1 | Deep audit section, statuses updated | Deep audit second pass |
| 2026-12-20 | 1.3 | ISS-0393. Cause: the "defensive" loop at the end of `describe_capabilities_with_schema` (from the first built-ins commit) put back every registry built-in missing from the index, which since per-user switches (`requires_user_enable`) includes every capability of a built-in plugin the user has NOT switched on, so the planner was shown tools it may not use (45 of 127, 21k of 89k prompt characters in the live harness) and a plan using one was refused (`builtin_missing_from_index`) and cost a full correction call. Change: the loop skips `requires_user_enable` entries. Test: `tests/orchestration/test_builtin_plugin_gating.py::test_the_planner_is_not_shown_a_plugin_the_user_has_not_enabled` (fails on the old code for all five families) | Fast planning ([PAI-LLM-012](../10_llm_and_voice/fast_planning_defaults.md)) |
| 2026-12-14 | 1.2 | `DeviceSelector.select` now prefers the requesting device among targets with an EQUAL score (and never over a better score or a pinned device); before, ties fell to the alphabetical device id. `TaskManager._pin_data_bound_device` pins the requester (or fails with `device_choice_needed`) for an unpinned step with a path parameter. Changes existing routing for every capability with tied scores: flagged for owner review (PAI-PLG-015, 5.9.2) | File path resolution step 11 |
| 2026-12-23 | 1.4 | ISS-0427: a capability list that was being built while something was switched is no longer cached | A switch could be ignored for up to 30 seconds |
| 2026-12-31 | 1.5 | ISS-0516. Cause: `_build_index` walked the enabled plugins in set order and the devices in query order, and `describe_capabilities_with_schema` takes the description and parameters of the FIRST target, so when several devices offer a tool (`files.*`, `camera.*`, `shell.exec`) the planner was shown another device's after a restart, and the choice of tools changed with it. Change: both are walked in id order. Which device RUNS a step was already ranked in a fixed order (`resolve`). Test: `tests/orchestration/test_router_stable_order.py` (fails on the old code) | One live scenario passed alone and failed in full runs |
