# Fast planning defaults (a plan in 1 to 3 seconds)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-LLM-012 |
| Title | Default model, reasoning levels and prompt layout that make a plan take 1 to 3 s instead of 9 s (median) |
| Module | [10 LLM and voice](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2026-12-20 |
| Last Updated | 2026-12-20 |
| Version | 1.0 |
| Related Documents | [PAI-LLM-010](reasoning_levels.md), [PAI-LLM-011](llm_providers_and_routes.md), [PAI-ORCH-036](../01_orchestration/speculative_planning.md), [capability routing](../01_orchestration/capability_routing.md) (ISS-0393), [PAI-FE-013](../13_frontend/request_timing.md), [PAI-ORCH-030](../01_orchestration/dag_planner/plan_scenarios_live.md) |
| Related ADRs | none |
| Implementation References | `config/config.yaml` (`llm_routes.planner*`, `llm_reasoning`), `src/pai/config/models/llm.py` (`LLMReasoningConfig`), `src/pai/config/models/orchestration.py` (`capability_retrieval`), `prompts/planning/goal_decomposition/v1.3.20.j2`, `src/pai/orchestration/capability_router.py` (`describe_capabilities_with_schema`) |

## 2. Problem Statement

Planning was the slowest part of a request. Measured on 2026-12-20 with the real planner stack (prompt, decomposer,
verifier, manifests) against the live gateway, on `tests/planning/live/test_planner_live.py` (12 goals, 32 checks):

| Planner | Checks | Median per goal | p90 | Worst |
|---|---|---|---|---|
| `alibaba/qwen3.8-27b`, reasoning `low` (deployed) | 30/32 | 9.0 s | 51 s | 84 s |

Stored traces (334 requests, November) showed the same: 95 to 99% of planning time is the model call. The causes,
each measured:

1. **Thinking.** With reasoning on, the planner wrote 1,100 to 3,100 output tokens for a plan of a few hundred; the
   time grew with them (13 to 16 s per 2-step plan on `qwen3.7-flash`; 40 to 84 s for long goals on `qwen3.8-27b`).
2. **Routes without a level keep the model's default.** Only `planner` and `chat` had an `llm_reasoning` entry, so
   `planner_correction` (and next stage, recovery, outline, expand, capability select, the fast router) thought by
   default: a correction took 9 to 22 s.
3. **Capabilities the user may not use were shown** (ISS-0393): 45 of 127 capabilities, 21k of 89k prompt characters;
   picking one cost a full correction call. Fixed in the router.
4. **The prompt defeated provider caching.** The current time (to the microsecond) sat before the 76k-character
   capability list, so two requests shared only the first 11.2k characters, and even the correction call of the same
   goal could not reuse the cached list.
5. **The fast router's classifier ran before planning** (2.1 to 2.5 s on about a quarter of acting requests). Handled
   by [PAI-ORCH-036](../01_orchestration/speculative_planning.md).

## 3. Goals and Non-Goals

### Goals
- A typical plan in 1 to 3 s with the shipped configuration, with plan quality at least as good as before.
- Every step on the way to a plan has an explicit reasoning level.

### Non-Goals
- Plans of five or more steps under 3 s: the time then goes into writing 500+ tokens of plan (3 to 6 s measured).
  Needs shorter plan JSON or streaming the plan into execution (future work).
- Changing a deployment's own `config/overrides.yaml`: a route saved in Settings still wins.

## 4. Current Implementation

Before this change: planner routes on `alibaba/qwen3.7-flash` in `config.yaml` (overridden to `qwen3.8-27b` in the
owner's `overrides.yaml`), `llm_reasoning: {planner: low, chat: none}`, prompt v1.3.18 (time before the capability
list), and the router listing switched-off built-in plugins (ISS-0393).

## 5. Proposed Design

### Model and reasoning (config.yaml)
- `planner`, `planner_correction`, `planner_next_stage`, `planner_recovery`, `planner_outline`, `planner_expand` on
  `airouter` / `deepseek/deepseek-v4-flash-0731`. `planner_capability_select` stays on `inclusionai/ling-3.0-flash`.
- `llm_reasoning` sets `none` on every one of those routes plus `planner_capability_select`, `chat_router` and `chat`.
  `LLMReasoningConfig` now declares them as fields (the strict config check accepts only declared keys, and Settings
  shows them as dropdowns).

### Prompt layout (`planning.goal_decomposition` v1.3.20, layout only)
v1.3.20 is v1.3.19 (the requirement checklist, PAI-ORCH-035 phase C, rendered only while its switch is on) with a new
order; the measurements below were taken with the checklist off, where the two render the same text.
Everything that is the same for every request of a user comes first (the rules, then the capability list); the
`## CONTEXT` block (time, timezone, source device) moved after the list, and the retry rule left the RULES list for its
own `## RETRY` section after the goal. No wording changed. Two goals now share 88.6k of 89k characters; a correction or
a retry shares the first call's whole prefix.

### Capability retrieval stays off
`orchestration.capability_retrieval` remains `false`: keyword retrieval took the median from about 2.2 s to 1.9 s and
92% of goals under 3 s, but passed only 25 and 30 of 32 checks (a needed family was sometimes not shown).

### Security and Reliability
No safety rule depends on the model or its reasoning: confirmation, authorization, `$ref` and taint checks are code.
The plan checker still refuses a bad plan and a correction call follows, now without thinking.

## 6. Design Alternatives

Measured on the same suite (with the ISS-0393 fix unless noted):

| Planner | Checks | Median | p90 | Goals under 3 s |
|---|---|---|---|---|
| `qwen3.8-27b`, `none` | 31/32 | 3.9 s | 17.6 s | 0% |
| **`deepseek-v4-flash`, `none` (chosen; 2 runs)** | **32/32, 32/32** | **1.9 to 2.5 s** | **5 to 6 s** | **67 to 75%** |
| `gpt-6-luna-fast`, `none` | 31/32 | 2.3 s | 5.2 s | 75% |
| `claude-haiku-5.5` | 31/32 | 2.9 s | 7.4 s | 58% |
| `deepseek-v4-flash` + keyword retrieval (2 runs) | 25/32, 30/32 | 1.9 to 2.0 s | 2.8 s | 92% |
| `gemini-2.5-flash-lite`, `nemotron-3.5-lightning`, `llama-3.3-70b` (no fix) | 19 to 22/32 | 2.1 to 2.7 s | | |
| `glm-4.7-flashx` (thinks regardless) | gateway probe only: 11 to 34 s per goal | | | |

- Cost per plan stays about the same (about $0.0023 against $0.0022): cheaper output, dearer input.
- Gateway prompt caching works (a repeated 23k-token prompt: first token 2.9 s to 1.0 s) but hits were unreliable for
  two DIFFERENT goals even with the new layout, so caching is a bonus on the gateway, not the plan. On a local vLLM
  with prefix caching the new layout pays every time. opencode sends explicit cache markers for Qwen models behind
  gateways; not tried here.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Do not list switched-off built-in plugins | Done | ISS-0393 |
| 2 | Planner model + reasoning for every planning route | Done | `config.yaml`, `LLMReasoningConfig` |
| 3 | Plan while classifying | Done | PAI-ORCH-036 |
| 4 | Prompt v1.3.20 layout | Done | `prompts/planning/goal_decomposition` |
| 5 | Keep capability retrieval off, with the numbers | Done | `config/models/orchestration.py` |

## 8. Implementation Status

Implemented 2026-12-20 (branch `perf/fast-planning`). A deployment whose `config/overrides.yaml` names other planner
routes (Settings) keeps them until changed in Settings.

## 9. Testing and Validation

- `tests/config/test_llm_reasoning_config.py::test_the_shipped_config_thinks_on_no_step_on_the_way_to_a_plan`
- `tests/prompts/test_goal_decomposition_cache_layout.py` (shared prefix, correction and retry keep it, nothing lost)
- `tests/orchestration/test_builtin_plugin_gating.py::test_the_planner_is_not_shown_a_plugin_the_user_has_not_enabled`
- Live: the planner suite above with the shipped code (see Change History for the run on the final code).

## 10. Known Limitations and Future Work

- Long plans (500+ output tokens) still take 3 to 6 s: shorter plan JSON (drop `name`), or run the first task while the
  rest of the plan streams.
- The live tests' `event_loop` fixture does not work with pytest-asyncio 1.5 (every test after the first in a file
  fails "Event loop is closed"); these measurements used `-o asyncio_default_fixture_loop_scope=module -o
  asyncio_default_test_loop_scope=module` (ISS-0394).
- The tiers comparison (`plan_tiers_live.md`, `--split dev`) should confirm the chosen model on the larger scenario set.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-20 | 1.0 | Initial design and implementation | Planning took 9 s (median), up to 84 s |
| 2026-12-22 | 1.1 | Test fix: the live planner tests run on one module-scoped loop (`loop_scope="module"` on the fixtures and a collection hook), not a custom `event_loop` fixture that pytest-asyncio 1.x ignores | ISS-0394 |

## 12. References

- [PAI-LLM-010 reasoning levels](reasoning_levels.md), [PAI-ORCH-036 speculative planning](../01_orchestration/speculative_planning.md)
- opencode (`packages/ai/src/cache-policy.ts`): stable prompt prefix, cache markers per provider, reasoning effort kept
  constant so the cache is not invalidated.
