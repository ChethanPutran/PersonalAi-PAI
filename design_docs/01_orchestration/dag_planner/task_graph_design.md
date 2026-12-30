# Task Graph Design (planning)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-003 |
| Title | Plan model, decomposition and verification |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented; Verified for decomposer/verifier/retrieval behaviour; defects F7, F27 |
| Created / Updated | 2026-12-11 / 2026-12-30 |
| Version | 1.18 |
| Related | [dependency_resolution.md](dependency_resolution.md), [task_output_transfer.md](task_output_transfer.md), [request_pipeline.md](../request_pipeline.md) |
| Implementation references | `src/pai/planning/models.py` (`TaskSpec`, `Plan`), `goal_decomposer.py` (`GoalDecomposer`), `planner.py` (`Planner`), `plan_verifier.py` (`PlanVerifier`), `coverage.py`, `capability_select.py`, `llm_capability_select.py`, `device_hint.py`; prompt `prompts/planning/goal_decomposition` |

## 2. Problem

Turn a free-text goal into a machine-checkable graph of capability calls before anything runs, so an unsafe or impossible plan is
rejected up front.

## 3. Current implementation

- **`TaskSpec`** (planner currency, deliberately not the runtime `Task`): `id`, `capability`, `parameters`, `depends_on`, `timeout` (default 10 s), `retry_count`, `preferred_device`, `metadata`, plus `requires_confirmation`, `confirmation_reason`, `retryable` filled from the capability manifest, never from model output. **`Plan`** holds specs, `task_map()` and `dependencies()`.
- **`GoalDecomposer`**: renders the versioned prompt (`planning.goal_decomposition`, variables declared in `_meta.yaml`, checked at `initialize()`), calls the LLM through `PromptGuard`, normalizes the JSON (`_normalize_tasks`), fills manifest-derived fields, can raise `ClarificationNeeded`, `DeviceCannotDo`, `PlanValidationError`.
- **Capability retrieval** (`orchestration.capability_retrieval`, default off; default mode `keywords`): shows the planner only the matching capability families — the top-ranked `capability_retrieval_families` plus every family with a strong rare id/synonym match, so multi-action goals do not hide action families; `%` in the goal is the token `percent`. Any failure shows the full list; a plan naming an unshown capability is re-planned with everything. Trace attributes on `decomposer.decompose`.
- **Retrieval modes** (`capability_retrieval_mode`, `planning/capability_retrieval.py`, one table `STEPS`): the choosers of a mode run in order and the first confident one decides.

  | Mode | Order |
  | --- | --- |
  | `keywords` (default) | word matching |
  | `llm` | model, then keywords |
  | `hybrid` | keywords, then model |
  | `rag` | index |
  | `rag_keywords` | index narrows, then keywords |
  | `rag_llm_keywords` | index narrows, then model, then keywords |
  | `tools` | words and meaning together, tool by tool |

  When none is confident the list the index narrowed is shown, or every tool if nothing narrowed it. `capability_keyword_ranking` picks how word matching scores in every mode with keywords: `weighted` (default) or `bm25`.
- **Index** (`planning/capability_index.py`): short texts per tool (name, first sentence, search words) and one per family summary, embedded with the memory embedding model (`VectorStore.embed`), kept in memory per text. The request and each of its parts are compared; `capability_rag_families` (14) families are kept, a third of that per part. It is passed over when there is no embedding model, nothing is close, it is not built within `capability_rag_timeout_seconds` (it goes on in the background), or the request is a short follow-up. Tool texts are only compared here, never shown to a model.
- **Single tools** (`tools`, `planning/tool_pick.py`, no model). Every tool is scored by its words (name, own search words, family words, description) plus its similarity from the index; the best 8 for the request and up to 7 for each of its parts (at least half the score of that part's best) are kept. Paths are left out of the comparison. A picked tool brings its `COMPANIONS` (`files.list|read|write`), the siblings its own text names (`search_mail` for `get_mail`) and its whole family when that has at most 3 tools. A connected service takes part only when the request has a word of its name, a search word no ordinary tool claims, or a part to which one of its tools is the closest and at least 0.5 similar. While the index is not ready, words alone decide.
- **Always shown** in every mode: only `chat.` (and `plan.continue` while a stage is left). The scheduler, the task list and the shell have to fit the request (owner, 2026-12-30); `ALSO_WHEN` brings the scheduler in for "remind", "every", "daily" and the like.
- **The model's second step** is one call over all chosen families with more than 6 tools, not one call per family. A chosen family it picks nothing from keeps its `COMPANIONS` instead of all its tools.
- **The index is built at startup** and after a settings reload, in the background (`TaskOrchestrator._warm_tool_index`); a reload keeps the vectors it has.
- **Comparison of `tools`** (2026-12-30, with every reviewed service connected: 305 tools, about 43k tokens; production's settings for `rag_keywords`: 10 and 8 families). Tuned on the development goals only.

  | Mode | Missing, 216 dev goals | Tools / tokens | Missing, 100 held-out goals | Tools / tokens |
  | --- | --- | --- | --- | --- |
  | `rag_keywords`, before this change | 24 | 57 / 8780 | not run | |
  | `rag_keywords`, with the new search words | 18 | 54 / 8113 | 12 | 66 / 10104 |
  | `tools`, without the half-score cutoff | 1 | 26 / 4467 | 2 | 33 / 5492 |
  | `tools` | 2 | 22 / 3736 | 3 | 29 / 4867 |

  Larger embedding models (`bge-small-en-v1.5`, `Qwen3-Embedding-0.6B`) gave the same misses in this mode and were 2 to 5 times slower on the CPU, so the memory model stays. No plan was made with a real model for this comparison.
- **Comparison** (`scripts/compare_capability_retrieval.py`, 2026-12-29, 169 tools, about 26k tokens; "missing" = goals whose list lacks a tool they need). The words behind `keywords` and `bm25` were written while looking at these goals (held-out ones included), so their numbers are flattering; the model's sample is small.

  | Mode | Missing, 216 dev goals | Tool text shown | Missing, 40 of them | Tool text shown | Median time |
  | --- | --- | --- | --- | --- | --- |
  | `keywords` | 0 | 37% | 0 | 36% | 8 ms |
  | `keywords`, bm25 | 7 | 29% | 2 | 26% | 7 ms |
  | `llm` | not run | | 1 | 8% | 524 ms |
  | `hybrid` | not run | | 0 | 33% | 11 ms |
  | `hybrid`, bm25 | not run | | 2 | 24% | 11 ms |
  | `rag` | 12 | 49% | 0 | 50% | 128 ms |
  | `rag_keywords` | 13 | 26% | 0 | 25% | 125 ms |
  | `rag_keywords`, bm25 | 17 | 25% | 1 | 22% | 109 ms |
  | `rag_llm_keywords` | not run | | 2 | 9% | 707 ms |

  The index misses tools a request implies without naming (`files.read` for "Show /data/pai/report.txt"). A missed tool costs one more planner call, not a wrong action.
- **`Planner`**: wraps decomposer + verifier (it no longer keeps plans: `active_plans`, `replan`, `get_plan` and `cancel_plan` were dead and leaked, ISS-0231), offers `chat_only_plan` for the fast route.
- **`PlanVerifier.verify`**: capabilities exist for the user, parameters match the schema, references legal (`_validate_references`; with `task_references` off any reference is an issue), coverage check (`coverage.py`: a deterministic "does the plan contain the kind of step the goal asks for" test), device suitability.
- Confirmation is never taken from the plan: `requires_confirmation` is re-read from the manifest (security note in CLAUDE.md).

## 4. Interfaces and data contracts

`TaskSpec`/`Plan` (`to_dict`/`from_dict`), `verify(plan) -> {…issues…}` dict, prompt variables in `prompts/planning/goal_decomposition/_meta.yaml`.

## 5. Implementation status

Implemented; verified by tests that pass (2026-12-11): `tests/planning/test_decomposer_manifest_and_clarify.py`, `test_plan_coverage.py`, `test_structured_params.py`, `test_capability_select.py`, `test_llm_capability_select.py`, `test_device_choice_and_replan.py`, `tests/prompts/test_goal_decomposition_prompt.py`.

Not audited line by line: `goal_decomposer.py` (1359 lines), the plan-verifier body beyond its entry points.

### Plan checks added after trace 194f5523 (2026-12-11)

The planner model (local Qwen3-32B) ignored prompt rules that already existed (one `files.grep` instead of one per entry, the phone rule, a `notifications.send` step), so these are deterministic checks in `planning/coverage.py`, run in `Planner.create_plan`; a gap triggers ONE re-plan, and whatever stays unmet is said to the user:
- `CoverageRule.needs_offered` and a `notify` rule (narrow regex): a "notify me" goal is only demanded when a notification capability is offered to this user (`coverage_issues(goal, tasks, offered=None)`); `unmet_requests` lists what the plan cannot do, and `_add_reply_notes` appends "Not done: ..." to the closing `chat.reply` (`raw: true`).
- `device_param_issues`: `to_device` / `from_device` must name a real device, with a kind check for "to my phone". `missing_device_kind`: when no device of the named kind exists the planner returns a question plan (`_ask_device_kind`) instead of guessing.
- `redundant_listing_issues`: a repeated `files.list` of the same place.
- `goal_decomposer._online_devices` now requires a live connection (`DeviceManager.is_connected`), not just a registered device.
- Tests: `tests/planning/test_plan_checks_trace_194f5523.py` (10), `test_plan_coverage.py`.
- Correction (CLAUDE.md and the comment at the former TODO in `goal_decomposer.py`): `TaskSpec.requires_confirmation` is never read from model output and is a seed that is always `False` at plan time; the gate is decided at run time (`task.confirm` span). Behaviour unchanged; only the wording was wrong. Plan and task views now also carry `manifest_asks` (`TaskSpec.metadata["manifest_asks"]`, set by `GoalDecomposer._normalize_tasks` from the capability's `requireConfirmation`): display only, nothing reads it to decide (ISS-0207; `tests/planning/test_manifest_asks_hint.py`).

## 6. Known limitations

- Serialization round trip: `TaskSpec.to_dict` omits `requires_confirmation`, `confirmation_reason` and `retryable`, and `from_dict` falls back to `retry_count=0` while the dataclass default is 3 ([ISS-0007](../../ISSUES.md)). Safe for confirmation because the manager re-reads the manifest; needs confirming for retry behaviour.
- A static plan cannot express "for each result" ([foreach_fan_out.md](foreach_fan_out.md), Proposed).
- Planner output quality depends on the model; there is no offline evaluation harness in `tests/` apart from `tests/planning/live` (deselected by default).

### Concurrency caps (2026-12-13, ISS-0260)

Three layers, outermost last: one run runs at most `DAGScheduler.max_concurrency` (4) steps at once; **one user** runs at most `orchestration.max_parallel_steps_per_user` (config.yaml: 8; 0 = no limit) steps at once across ALL their runs (chat, schedules, agents), shared through a per-user slot (`_UserSlot`, acquired after the run's own slot, forgotten when nobody holds or waits); one device holds at most `executor.max_concurrent_tasks` one-shot calls (`DeviceExecutor.max_in_flight_per_device`, ISS-0240). A step over a cap waits its turn, first come first served; a step that waits for a human approval holds its slot while it waits. There is still no cap shared by ALL users, and no priority between users or runs.

## Deep audit 2026-12-11

Verified by the named tests (730 passed). Adversarial plans through `PlanVerifier` (fakes, `PlanVerifier(None)` so routing is skipped): duplicate ids, unknown deps, self deps, cycles, `$ref` without dependency, `$ref` with the flag off, `$ref` into `shell.exec`/`chat.reply`/`transfer.send`/`device_id` are all reported. Capability retrieval cannot smuggle a capability: `_normalize_tasks` validates against the full list and an unshown name only triggers a bounded re-plan (F30, refuted as a risk). Model-written `metadata` is dropped, only schema-derived `ref_param_types` is set.

Corrections to section 3: `requires_confirmation` / `confirmation_reason` are **not** filled from the manifest on the planner path (`goal_decomposer.py:927` is a TODO), so they are always False there; the real gate is authorization and `confirming_builtins` at run time (F27). `_check_precondition` is called but is a no-op for real manifests (F7: `rm -rf /tmp/x` and `ls; rm -rf /` accepted at plan time).

ISS-0007 re-checked: `to_dict` loses `requires_confirmation`, `confirmation_reason`, `retryable`; `retry_count` is kept (so the "0 default" only matters for dicts that lack the key); nothing in `src/` calls `TaskSpec.from_dict`/`Plan.from_dict`, so it is a dead path (F28). `TaskSpec.retry_count` is the retry budget and 0 means the default 3 (F17).

Full list with reproductions: [deep_audit_findings.md](../deep_audit_findings.md); test mapping: [test_traceability.md](../test_traceability.md).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-11 | 1.1 | Deep audit section, statuses updated | Deep audit second pass |
| 2026-12-11 | 1.2 | Deterministic plan checks (device parameters, notify limit, redundant listing, live-connection device list); `requires_confirmation` wording corrected | Trace 194f5523 |
| 2026-12-11 | 1.3 | Device kinds: `device_hint.KINDS` is the one word->type table (mobile/smartphone/iphone = phone, laptop = desktop = computer); the DEVICES block also lists OFFLINE devices and the kinds with none online; `missing_device_kind` covers "notify/ping/text my mobile" with any tool step and asks instead of guessing (question names an offline device of that kind). Tests: `tests/planning/test_plan_checks_trace_194f5523.py`, `test_device_choice_and_replan.py` | Trace 6965c768: "notify my mobile" asked which device is the phone and offered the server |
| 2026-12-12 | 1.4 | Planner no longer holds `active_plans`; `replan`/`get_plan`/`cancel_plan` removed | ISS-0231 |
| 2026-12-12 | 1.5 | `_validate_params` checks all six JSON types; `DAGScheduler.execute` refuses duplicate task ids | ISS-0232 |
| 2026-12-12 | 1.6 | `DAGScheduler.execute(prior_outputs=)`: steps with a stored output are reused, not run (`DagResult.reused`), taint computed as for a step that ran | ISS-0238 |
| 2026-12-13 | 1.7 | Per-user step cap (`orchestration.max_parallel_steps_per_user`, default 8 in config.yaml) | ISS-0260 |
| 2026-12-13 | 1.8 | Steps of one plan that touch the same file are ordered by `planning/resources.py` when `orchestration.resource_locks` is on (default off); see [resource_locking.md](resource_locking.md) (PAI-ORCH-026, ISS-0267) | Delivery item 8 |
| 2026-12-20 | 1.9 | Capability retrieval keeps strong-hit families alongside top-ranked families, adds targeted synonyms and `%`/`percent` tokenization; 316-goal offline regression test | ISS-0388 |
| 2026-12-23 | 1.10 | A denied step keeps the user's reason and `cancel_outcome` (`TaskManager.cancel` alone stores the end) | ISS-0425 |
| 2026-12-23 | 1.11 | The same when `cancel()` finishes while the stopping step reads the task: the step asks who stores the end before it reads | ISS-0429 |
| 2026-12-23 | 1.12 | A stopped step is `cancelled` in the plan at every point of its start (`TaskManager._submit_step`), also when it was not handed over yet or the stop surfaced as an ordinary error | ISS-0440 |
| 2026-12-29 | 1.13 | The short follow-up rule (fewer than 4 words, nothing used before in the chat: show every capability) no longer counts the message being planned as history and applies to keyword matches only; the model selector's choice is kept (`goal_decomposer.has_earlier_turns`) | ISS-0450 |
| 2026-12-29 | 1.14 | The family selector describes each family as a whole: `BuiltinPlugin.summaries` for built-ins, the connector file's `description` for connected services, the tools' names for the rest (`describe_family`, 140 characters), instead of the first 70 characters of its alphabetically first tool. Offline catalogue plus 10 connected services, 316 tier goals and paraphrases, `Qwen/Qwen3-32B-AWQ` at temperature 0, one run: every needed family chosen for 300 goals against 274 (5 goals got worse) | ISS-0452 |
| 2026-12-29 | 1.15 | `llm` mode: when the model does not choose in time (or at all), the keyword selector does; `capability_selector_timeout_seconds` covers the whole choice; a failed second round keeps the chosen families whole. `hybrid` is unchanged | ISS-0467 |
| 2026-12-29 | 1.16 | New retrieval modes `rag`, `rag_keywords`, `rag_llm_keywords`, the `bm25` word ranking and a script that compares every mode; the choice moved from `GoalDecomposer` to `CapabilityRetriever`. The default stays `keywords`; `config-dev.yaml` uses it too (was `hybrid`) | Try which way of choosing tools works best |
| 2026-12-29 | 1.17 | The tool selection settings (`orchestration.capability_*`) apply with Reload system, without a restart (`TaskOrchestrator.apply_tool_selection`, group `tool_selection`) | ISS-0470 |
| 2026-12-30 | 1.18 | Retrieval mode `tools` (single tools), search words per tool, connected services only when meant, only `chat.` always shown, one model call for the second step, index built at startup | ISS-0512 |
