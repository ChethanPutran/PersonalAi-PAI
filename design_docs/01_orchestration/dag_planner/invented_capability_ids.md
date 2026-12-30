# Invented Capability Ids (did-you-mean feedback and constrained ids)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-032 |
| Title | The planning model writes a capability id that does not exist: feedback, constrained decoding, no auto-rewrite |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented: did-you-mean feedback always on; `orchestrator.constrain_capability_ids` (default off) for a `local` (vLLM) provider |
| Created / Updated | 2026-12-14 / 2026-12-14 |
| Version | 1.1 |
| Related | [plan_scenarios_live.md](plan_scenarios_live.md), [plan_checks.md](plan_checks.md), [../../10_llm_and_voice/llm_router_and_providers.md](../../10_llm_and_voice/llm_router_and_providers.md) |
| Implementation references | `planning/did_you_mean.py`, `planning/plan_schema.py`, `planning/goal_decomposer.py` (`_normalize_tasks`, `_planner_request`), `llm/models.py` (`LLMRequest.json_schema`), `llm/router.py` (`_apply_constraint`), `config/models/orchestration.py` |

## 2. Problem Statement

`Qwen3-32B-AWQ` sometimes names a capability that does not exist (`maps.find`, `llm_reason`), mostly on long plans. `GoalDecomposer._normalize_tasks` rejects the plan ("requested capability X, which is not available for this user. Available: [...]") and the planner re-plans with that text. The message listed every id alphabetically, around 160 of them, so the model had to find the right one itself.

## 3. Design

1. **Did-you-mean feedback (always on).** The rejection now starts with `Did you mean 'a' or 'b' or 'c'?` (`did_you_mean.nearest_capability_ids`): ids of the same family (text before the first dot) first, ranked by word overlap (with a few synonyms: find to search, add to create ...) mixed with character similarity; ids of other families only when clearly close (score 0.5); at most 3; nothing close gives no sentence. The full list still follows.
2. **Constrained ids (flag, default off).** `orchestrator.constrain_capability_ids`: the planner request carries `LLMRequest.json_schema` (an array of tasks whose `capability` is an enum of the ids it was shown, plus `chat.reply`/`chat.ask`, `plan.continue` only while staged planning is on; other keys stay open). `LLMRouter._apply_constraint` turns it into `response_format: {type: json_schema}` ONLY for the `local` provider (vLLM, verified live: the server returned `maps.search_places` when the prompt asked for `maps.find`). Any other provider gets nothing. If the server answers HTTP 400 naming the schema, the call is repeated once without it and the provider is remembered as refusing for the process (trace attributes `schema_constrained`, `schema_refused`). A caller's own `response_format` wins. Retrieval note: the enum is the SHOWN list, so a family hidden by capability retrieval cannot be chosen (the widen-on-miss re-plan never fires while constrained).
3. **No silent rewrite.** An unknown id is never replaced by the nearest one: the plan is rejected, the suggestion is text for the model, and a test asserts the plan with the guess is still refused. An unverified guess must never run.

## 4. Measurements (live, Qwen3-32B-AWQ, 2026-12-14)

24 long goals (`tests/planning/live/long_plan_goals.py`, five or more steps over several families), 1 sample each, 3 at a time on a shared endpoint, prompt v1.3.12. A plan counts when `_normalize_tasks` rejected an unknown id at least once.

| Mode | Plans | Plans with an invented id | Plans that ended on an unknown id | Other failures (timeouts, other rules) |
|---|---|---|---|---|
| base (no suggestion, no constraint) | 24 | 3 (all `llm_reason`) | 0 (the re-plan fixed all 3) | 11 |
| did-you-mean only | 24 | 0 | 0 | 12 |
| did-you-mean + constrained ids | 24 | 0 | 0 | 5 |

Reading: the unconstrained rate is about 3 of 24 (12 percent, small sample). Constraint made it 0 of 24; the did-you-mean run also saw 0 of 24, which is within sampling noise of 12 percent, so its effect on convergence is NOT shown by this data (the 3 base cases converged anyway on the retry). Many "other failures" were `LLMProviderError` (timeouts while the endpoint was shared by other runs) and are not about ids. The observed invented id was `llm_reason` (a name from the older executor world), not the `maps.find` seen before.

## 5. Known Limitations

- The did-you-mean effect on the retry is covered by unit tests only; live it was not distinguishable from noise.
- Constrained decoding is verified only on vLLM; other providers are untouched. It makes the output slower on the first request of a new schema (grammar compile) and adds the id list to the request.
- `tests/planning/live/test_invented_ids_live.py` asserts zero unknown-id rejections with the flag on (6 goals, live only).

## 6. Tests

`tests/planning/test_invented_capability_ids.py`, `tests/llm/test_schema_constraint.py`; live: `tests/planning/live/test_invented_ids_live.py`.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-14 | 1.0 | Initial document | ISS-0313 |
| 2026-12-30 | 1.1 | The refusal names the closest ids only, no longer every available one; with nothing close it says to leave the step out | ISS-0490: every id in the message was added to the next prompt |
