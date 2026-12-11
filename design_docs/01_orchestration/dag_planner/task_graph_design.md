# Task Graph Design (planning)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-003 |
| Title | Plan model, decomposition and verification |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [dependency_resolution.md](dependency_resolution.md), [task_output_transfer.md](task_output_transfer.md), [request_pipeline.md](../request_pipeline.md) |
| Implementation references | `src/pai/planning/models.py` (`TaskSpec`, `Plan`), `goal_decomposer.py` (`GoalDecomposer`), `planner.py` (`Planner`), `plan_verifier.py` (`PlanVerifier`), `coverage.py`, `capability_select.py`, `llm_capability_select.py`, `device_hint.py`; prompt `prompts/planning/goal_decomposition` |

## 2. Problem

Turn a free-text goal into a machine-checkable graph of capability calls before anything runs, so an unsafe or impossible plan is
rejected up front.

## 3. Current implementation

- **`TaskSpec`** (planner currency, deliberately not the runtime `Task`): `id`, `capability`, `parameters`, `depends_on`, `timeout` (default 10 s), `retry_count`, `preferred_device`, `metadata`, plus `requires_confirmation`, `confirmation_reason`, `retryable` filled from the capability manifest, never from model output. **`Plan`** holds specs, `task_map()` and `dependencies()`.
- **`GoalDecomposer`**: renders the versioned prompt (`planning.goal_decomposition`, variables declared in `_meta.yaml`, checked at `initialize()`), calls the LLM through `PromptGuard`, normalizes the JSON (`_normalize_tasks`), fills manifest-derived fields, can raise `ClarificationNeeded`, `DeviceCannotDo`, `PlanValidationError`.
- **Capability retrieval** (`orchestration.capability_retrieval`, default off; modes `keywords|llm|hybrid`): shows the planner only the matching capability families. Any failure shows the full list; a plan naming an unshown capability is re-planned with everything. Trace attributes on `decomposer.decompose`.
- **`Planner`**: wraps decomposer + verifier, holds `active_plans`, offers `chat_only_plan` for the fast route.
- **`PlanVerifier.verify`**: capabilities exist for the user, parameters match the schema, references legal (`_validate_references`; with `task_references` off any reference is an issue), coverage check (`coverage.py`: a deterministic "does the plan contain the kind of step the goal asks for" test), device suitability.
- Confirmation is never taken from the plan: `requires_confirmation` is re-read from the manifest (security note in CLAUDE.md).

## 4. Interfaces and data contracts

`TaskSpec`/`Plan` (`to_dict`/`from_dict`), `verify(plan) -> {…issues…}` dict, prompt variables in `prompts/planning/goal_decomposition/_meta.yaml`.

## 5. Implementation status

Implemented; verified by tests that pass (2026-12-11): `tests/planning/test_decomposer_manifest_and_clarify.py`, `test_plan_coverage.py`, `test_structured_params.py`, `test_capability_select.py`, `test_llm_capability_select.py`, `test_device_choice_and_replan.py`, `tests/prompts/test_goal_decomposition_prompt.py`.

Not audited line by line: `goal_decomposer.py` (1359 lines), the plan-verifier body beyond its entry points.

## 6. Known limitations

- Serialization round trip: `TaskSpec.to_dict` omits `requires_confirmation`, `confirmation_reason` and `retryable`, and `from_dict` falls back to `retry_count=0` while the dataclass default is 3 ([ISS-0007](../../ISSUES.md)). Safe for confirmation because the manager re-reads the manifest; needs confirming for retry behaviour.
- A static plan cannot express "for each result" ([foreach_fan_out.md](foreach_fan_out.md), Proposed).
- Planner output quality depends on the model; there is no offline evaluation harness in `tests/` apart from `tests/planning/live` (deselected by default).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
