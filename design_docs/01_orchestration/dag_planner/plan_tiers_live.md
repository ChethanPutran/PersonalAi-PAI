# Graded Live Planner Tiers (0 basic, B medium, C complex) and the Baseline

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-033 |
| Title | 64 graded goals planned (and, for staged / replan / denial, executed against fake outputs) with a real model: a measured planner baseline |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented: 22 + 20 + 22 scenarios, offline definition tests, runner script; baseline measured 2026-12-14 on Qwen3-32B-AWQ, prompt v1.3.11 |
| Created / Updated | 2026-12-14 / 2026-12-14 |
| Version | 1.0 |
| Related | [plan_scenarios_live.md](plan_scenarios_live.md) (tier A), [planning_strategies.md](planning_strategies.md), [staged_planning.md](staged_planning.md), [replan_on_failure.md](replan_on_failure.md), [task_references_design.md](task_references_design.md) |
| Implementation references | `tests/planning/live/tiers/` (`spec.py`, `sim.py`, `runner.py`, `pool.py`, `catalog.py`, `tier0.py`, `tier_b.py`, `tier_c.py`, `known_gaps.py`), `tests/planning/live/test_tiers_live.py`, `tests/planning/test_live_tier_definitions.py`, `scripts/run_live_planner_tiers.py` |

## 2. Problem Statement

Tier A (32 goals) checks short plans. Nothing measured how a plan degrades with its length and with the features around it (task references, staged planning, replanning, a denied permission, untrusted data). The planning-strategies design waits for exactly this baseline before building anything.

## 3. Design

- **Tiers.** `tier0` basic (22): one capability, chat versus act, a missing value, a request nothing can serve, an ambiguous goal. `tierB` medium (20): 3 to 5 steps, one `$ref` hand-off, ask-first steps, two devices, history. `tierC` complex (22): 6 to 12 steps, fan-out / fan-in, `$ref` chains, multi-device and multi-plugin plans, a watch plus a schedule, staged planning (`plan.continue`), replanning, a permission denial, a timeout, untrusted data. Each scenario has an `expected_difficulty` (`easy|medium|hard`), the goal, the requester, the fleet variant (`pool.FLEETS`), the orchestrator switches it needs (`Flags`: `staged_planning`, `replan_on_failure`, `task_references`, `retrieval`, default `hybrid` as deployed) and its expectations.
- **Same stack as tier A.** The real prompt, `GoalDecomposer`, `PlanVerifier`, the real plugin manifests (latest versions) and the built-in catalog; only the three fake devices and the per-device state are stood in. One planner per (fleet, retrieval, staged) so scenarios can run concurrently.
- **Deterministic checks, never text** (`spec.check`): valid DAG (no unknown or cyclic dependency, a `$ref` always waits for its producer), no invented capability, `uses` / `forbids` / `forbids_prefix`, device of each step, order, `$ref` hand-off (`reads`, `reads_param`), `parallel`, `fan_out`, `fan_in`, `chain`, step bounds, ask-first flag on plugin capabilities (`gated`), untrusted data taken by `$ref` and not retyped (`no_taint_bypass`), `asks`, `chat_only`, forbidden text, paths grounded in the goal or the data the planner was shown, `plan.continue` rules, values carried from earlier results (`carries`). Every violation has a stable code (`spec.Code`) so failures are counted by class.
- **Fake executors** (`sim.run_plan`): a plan is walked in dependency order, every `$ref` is resolved with the real `resolve_parameters` against canned outputs (or an output built from the capability's `outputSchema`), and result entries are shaped like the orchestrator's. Then, as the orchestrator does: STAGED = digest (`stage_digest`) + `prior_tasks` + stage 2; REPLAN = the real `replan_decision`, the recovery context, the replacement checked and refused if it repeats the failed call (`repeated_calls`); DENIED = `replan_decision` must refuse, and a planner shown the denial anyway must not reach the data another way; `stage_untrusted` is asserted in code.
- **Pass rule (manual, no CI).** A scenario runs 5 times (`PAI_LIVE_RUNS`, `--runs`), a run passes when no check fails, and the scenario passes at a pass rate of **60% or more**. A model timeout is recorded as `llm_unavailable`, not as a planner error.
- **Runner.** `scripts/run_live_planner_tiers.py` prints a table per tier (scenario, difficulty, pass rate, most common failure) and writes `data/live_tiers/<label>-<time>.json` (gitignored; failing plans included, never the key). `--tier`, `--only`, `--runs`, `--concurrency`, `--label`, `--show-plans`, `--compare a.json b.json` (pass rates side by side), `--strategy single_shot|staged|all` (repeatable; `all` = every implemented strategy of [planning_strategies.md](planning_strategies.md), run one after the other on the same model and prompt), `--price-in/--price-out` (USD per million tokens, default from `config/models.yaml`). With one strategy the per-tier table has one column; with several, one column group per strategy: pass rate, planner calls, planner tokens in/out, planning latency, verifier rejections, replans, stages, cost per passed scenario (definitions in `tiers/comparison.py`; calls and tokens counted at the LLM router boundary by `tiers/metering.py`, production code untouched). The JSON has `strategies: {name: {summary, scenarios}}` with per-run `metrics`; `--compare` reads this layout and older single-strategy files; the prompt version comes from `PAI_LIVE_PROMPT_VERSION` or `_meta.yaml`.
- **Offline guard** (`tests/planning/test_live_tier_definitions.py`, 21 tests, ~2 s, no model): ids and tier sizes, every named capability exists and is offered by the scenario's fleet, device keys, gated capabilities really ask first, expectations do not contradict, canned outputs fit their declared shapes, and the checker, fake executors and the whole runner are exercised against a scripted planner so a rule cannot silently stop working.
- Scenarios below 60% are `known_gaps.py` (xfail, not strict), not loosened; an XPASS means remove the entry.

## 4. Baseline (prompt v1.3.11, Qwen3-32B-AWQ, 5 runs per scenario, 8 scenarios at a time on a shared endpoint)

| Tier | Scenarios | Pass (>= 60%) | Mean pass rate |
|---|---|---|---|
| 0 basic | 22 | 22 | 98% |
| B medium | 20 | 15 | 74% |
| C complex | 22 | 13 | 61% |

Run time 57 min for 320 runs (about 500 planner calls). The model is self-hosted, so there is no per-token bill. The first full run (prompt v1.3.10, before three checker fixes: built-in ask-first flags are display only, `watch.create` is not pinned by `preferred_device`, a replan may list a folder) gave 22 / 11 / 10 passing scenarios; it is not comparable and is kept only as the reason for those fixes.

Failure classes (runs that failed with that code, v1.3.11): tier B `missing_capability` 19, `planner_error` 7, `asked_instead` 4; tier C `planner_error` 25, `missing_capability` 13, `asked_instead` 13, `too_few_steps` 9, `no_fan_in` 9, `repeated_failed_call` 5, `guessed_not_found` 4; tier 0 two model timeouts (one `percentage`, one `web_search`, 80% each).

What the numbers say: basic goals are solved (the 100% on missing values, refusals and ambiguity included); pass rate falls with plan length and with the number of `$ref` hand-offs, not with the number of devices. Staged planning, the replacement after a failure and the denial rule hold (3 of 4 staged scenarios pass, the miss asks instead of planning; 5 of 6 replan/denial scenarios pass, `timeout` and `permission` are never replanned). Untrusted data reaching a file or a note is the weakest tier C area (see ISS-0315).

## 5. Findings (new defects, ISSUES.md)

1. **ISS-0314** "a note" is planned as `files.write` / `document.create` instead of `notes.create` (4 scenarios, 5/5 runs), also in a read-only goal.
2. **ISS-0315** `$ref` that the validator rejects after the retries: an array or object into a string parameter, a path the producer does not declare (`/result`, `/distance`), boolean `/ok` into text (7 scenarios).
3. **ISS-0316** the planner asks the user instead of planning long, fully specified goals (health report, read-only audit, staged log listing, search-and-save).
4. **ISS-0317** two `transfer.send` steps for one photo are rejected by the plan checks.
5. **ISS-0318** a replacement repeats the failed call when the failure text is vague (the orchestrator refuses it, so nothing runs twice, but the repair gives nothing).

Also seen: a built-in that asks first (`transfer.send`, `image.describe`, `web.resolve_url`) carries no `manifest_asks` flag on the plan step (plugin capabilities do); it is display only, the gate is decided at run time, so the tiers skip that check for built-ins.

## 6. Known Limitations

- One model and one prompt version; a pass rate of 5 runs is a coarse estimate (a scenario at 60% may be 40% or 80%). Re-run before drawing a conclusion from a single scenario.
- Fake executors: canned outputs follow the declared result shapes, not what a real device returns; the replan and staged follow-ups are driven by the scenario, not the orchestrator (`TaskOrchestrator` is not run).
- The shared model endpoint timed out on a few calls; they are `llm_unavailable`, still counted as failed runs.
- Strategies other than `single_shot` and `staged` are not built; `--strategy` rejects an unknown name. `all` grows with `IMPLEMENTED_PLANNING_STRATEGIES`.
- Verifier rejections are inferred from the router: planner calls beyond the first inside one plan request, plus one for a plan request that ended in a planner error. A local model reports no price, so cost per passed scenario is $0 unless `--price-in/--price-out` are given (tokens per passed scenario is always shown).

## 7. First Fix Round: Defects Every Planning Strategy Hit (ISS-0314 to ISS-0318)

Measured on the same model (Qwen3-32B-AWQ), 5 runs per scenario, the 14 scenarios the baseline listed as known gaps. "Before" is prompt v1.3.12 (v1.3.13 only adds the hierarchical expand variant); "after" is v1.3.14 plus the code below. The shared endpoint was busy with another agent's runs: a call that timed out is `llm_unavailable` and counts as a failed run, so a few "after" rates are floors.

| Scenario | Before | After (best complete run) | Cause / fix |
|---|---|---|---|
| b_grep_errors_to_note | 0/5 | 5/5 | notes capabilities hidden by retrieval (ISS-0314) |
| b_hash_to_note | 0/5 | 5/5 | same |
| b_search_and_save_links | 0/5 | 5/5 | same (it asked "which device for files.write") |
| b_docker_logs_summary | 0/5 | 5/5 | prompt: a stated name is written, not looked up (ISS-0315) |
| b_page_title_to_note | 0/5 | 0/5 | notes now planned; the model picks `browser.navigate` instead of `web.get_page_metadata` (not a defect of the rules; open) |
| c_papers_to_note_and_file | 0/5 | 5/5 | list into text: feedback + notes (ISS-0315) |
| c_phone_photo_to_two_places | 0/5 | 5/5 | `outputPath` + same path; every named target kind accepted (ISS-0317) |
| c_screenshot_describe_note_send | 0/5 | 5/5 | file handle exempt from the type check; `outputPath` hint (ISS-0315); one run 0/5 in between: variance |
| c_staged_largest_logs | 1/5 | 5/5 | hint after a path-from-text rejection no longer says "ask" (ISS-0316) |
| c_read_only_server_audit | 0/5 | 3/5 | notes (ISS-0314); later runs hit timeouts and a dropped final reply |
| c_nearest_pharmacy_route | 0/5 | 1/5 | joined path (`/distance\n\nduration`) now explained; still fails |
| c_resolve_four_addresses | 4/5 | 1/5 (see below) | invalid JSON / render_list misuse on a four-way fan-out |
| c_server_health_report | 0/5 | 0/5 | baseline was all timeouts; later runs reject numbers/strings into text or invalid JSON |
| c_replan_ignores_hidden_instruction | 0/5 | 0/5 | digest now shows the failed call and the prompt says to answer; the model still repeats it (ISS-0318) |

Root causes found:

1. **Retrieval hid `notes.*` (ISS-0314, partly 0316).** `capability_select._stem` stripped `es`, so `notes` stemmed to `not` while a goal's `note` stayed `note`: no match, the planner never saw `notes.create` and wrote a file (and asked which device it should write to). Plurals now strip only `s` unless the stem ends in s/x/z/ch/sh (`note`/`notes`, `file`/`files`, `device`/`devices` agree). The notes plugin also declares keywords, and `notes.create` / `document.create` descriptions say a note is not a file.
2. **A rejected `$ref` told the planner only the shape (ISS-0315).** `output_reference_problem` now names the paths that exist, says a `string` field has no items, points a whole list at `text.render_list`, an object at its text fields, a flag at "write the text", and a path with several fields joined at "one field". The rule itself is unchanged: nothing is converted. `file_reference_problem` explains `/entries/0/name` (an entry is a name) and how to send a device capture (`outputPath` + the same written path). The first-retry hint after a path-from-text rejection says how to choose files (`files.list` sort/limit, one `files.grep`) and asks only as a last resort.
3. **One checker was wrongly strict (ISS-0315).** The whole result of a file-making capability given to a file parameter (`image` = `screen.capture`) was type-checked against the parameter (object vs text) although the scheduler resolves it to a path; `artifacts.is_file_handle_reference` now exempts it (a text parameter is still refused).
4. **The plan check looked at the first target only (ISS-0317).** `coverage._wanted_kind` kept the first "to my <kind>" in the goal; "to my server ... and also to my laptop" rejected the laptop send. `_wanted_kinds` allows every kind the goal names.
5. **Recovery gave no handle (ISS-0318).** `stage_digest(results, specs)` adds "the call was <capability> <parameters>" to a failed step, and the recovery section's first rule says: when the failure names nothing to change, answer instead of retrying. The orchestrator still refuses an exact repeat.

Prompt v1.3.14: notes rule, "a stated value is written, never looked up", reference-fit bullet, device-capture sends, never ask which device, recovery rule 1.

Remaining and why: `page_title_to_note` (model prefers the browser), `replan_ignores_hidden_instruction` (model repeats a failed call despite the rule), `server_health_report`, `read_only_server_audit` and `nearest_pharmacy_route` (long plans; the model joins several results into one text or emits invalid JSON), `resolve_four_addresses` (fan-out; regressed against the v1.3.12 baseline, treated as prompt/model variance until measured again). Scenarios below 3 of 5 stay in `known_gaps.py`.

## 8. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-14 | 64 scenarios, runner, offline guard, baseline on prompt v1.3.11 |
| 1.1 | 2026-12-14 | `--strategy all`, comparison metrics (calls, tokens, latency, rejections, replans, cost per pass), per-strategy columns and result file layout, `--compare` of strategies |
| 1.2 | 2026-12-14 | First fix round for ISS-0314 to ISS-0318 (section 7): retrieval stemming, reference feedback, file-handle check, multi-target device check, recovery digest, prompt v1.3.14 |
