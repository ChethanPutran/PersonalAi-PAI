# Planning Strategies (single shot, staged, hierarchical, auto)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-031 |
| Title | Selectable planning strategies: `single_shot`, `staged`, `hierarchical`, `auto` (`orchestrator.planning_strategy`) |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Phase 1 done (interface and no-op move): `PlanningStrategyName`, the `PlanningStrategy` protocol, `StrategyRegistry`, `SingleShotStrategy` and `StagedStrategy` wrapping today's code, `orchestration.planning_strategy` (+ the `staged_planning` alias), the `planning` live reload group, the dev-only per-request override and the `orchestrator.strategy` trace span. `hierarchical` and `auto` are named in the enum but refused by the config until phases 3 and 4. Phase 2 done: the tier runner compares strategies (`--strategy all`, calls, tokens, latency, rejections, replans, cost per pass; section 10.2). Phase 3 done: `hierarchical` is built and selectable (outline, expand one step at a time, run, revise, re-expand once, budgets, persistence, resume, cancel; section 10.3); Phase 4 done: `auto` (section 4.4, measured in 11.6); a strategy name is never refused any more. Tests: `tests/planning/test_planning_strategies.py`, `test_hierarchical_outline.py`, `test_hierarchical_run.py`, `tests/orchestration/test_hierarchical_orchestrator.py`, `tests/prompts/test_hierarchical_prompts.py`, `tests/security/test_hierarchical_security.py` |
| Created / Updated | 2026-12-14 / 2027-01-02 |
| Version | 1.1 |
| 0.6 | 2026-12-15 | Added the optimisation framing, targets and budget (section 11.5), proposed for the owner to confirm |
| 0.4 | 2026-12-14 | Phase 2 built: strategy comparison in the tier runner (section 10.2) |
| Related | [staged_planning.md](staged_planning.md) (PAI-ORCH-018, the data channel, taint and `plan.continue`), [replan_on_failure.md](replan_on_failure.md) (PAI-ORCH-022), [plan_scenarios_live.md](plan_scenarios_live.md) (tier A), [plan_tiers_live.md](plan_tiers_live.md) (PAI-ORCH-033, tiers 0, B and C and the baseline), [builtin_switching_and_text.md](../../12_builtin_plugins/builtin_switching_and_text.md) (`text.render_list`, list to text), [invented_capability_ids.md](invented_capability_ids.md) (PAI-ORCH-032),  [task_references_design.md](task_references_design.md) (PAI-ORCH-013, `$ref`, taint), [plan_checks.md](plan_checks.md) (PAI-ORCH-017), [../execution_engine/plan_persistence.md](../execution_engine/plan_persistence.md) (PAI-ORCH-020), [../../11_agents_and_automation/README.md](../../11_agents_and_automation/README.md) (long-running agents, a different mechanism) |
| Implementation references (planned) | `planning/strategies/` (new: `base.py`, `single_shot.py`, `staged.py`, `hierarchical.py`, `auto.py`, `outline.py`), `planning/planner.py` (`Planner.create_plan` becomes the single-shot strategy's body), `orchestration/orchestrator.py` (`_run_next_stage`, `_execute_plan`), `config/models/orchestration.py`, `config/reload.py` (`LIVE_GROUPS`), `scripts/run_live_planner_tiers.py` |

## 2. Problem Statement

Today there is one way to turn a goal into work: the planner writes the whole plan in ONE model call. Two add-ons exist behind flags: `staged_planning` (stop at `plan.continue`, plan the rest from the real results, at most 4 stages) and `replan_on_failure` (replace the failed part). They cover short and medium goals well, but a long goal ("research three options, compare them, write a note, send it to my other device, schedule a reminder, watch the result") has two problems:

1. **One prompt holds the whole plan.** Every step's capability, parameters and data flow must be right at once. The longer the plan, the more often the model invents a capability id, binds a `$ref` to the wrong producer or passes a list where text is needed. A mistake anywhere makes the verifier reject or re-plan the whole thing.
2. **The later steps are guesses.** A step that depends on what an earlier one finds is planned before that result exists. Staged planning fixes this but only in two to four coarse stages, with no outline that survives between stages and no way for the user to see where the work stands.

There is also no way to compare approaches. A different strategy cannot be tried on the same goals without editing code, so "which approach is best for which kind of goal" is guessed, not measured.

## 3. Goals and Non-Goals

### Goals
- Make the planning approach a named, switchable setting, chosen from the Settings page and changeable on the running server, with the current behaviour as the default.
- Add a **hierarchical** strategy: plan a short outline first, expand ONE outline step into concrete tasks at a time with the earlier results in view, and revise the rest of the outline when a result changes things.
- Add an **auto** strategy that picks one of the other three for a goal, with a recorded reason.
- Make the strategies comparable: the same scenarios run under each, with pass rate, planner calls, tokens and time side by side, and every trace says which strategy planned the request.
- Keep every safety rule exactly as is. A strategy decides HOW a plan is produced, never WHAT is allowed to run.

### Non-Goals
- Replacing long-running agents (`agent.start`, a ReAct loop with its own tools). An agent chooses one action at a time with no plan graph; a strategy here still produces `TaskSpec`s that go through the verifier, the scheduler and the approval dialog. Open-ended work that cannot be outlined stays an agent's job.
- Changing the verifier, `DAGScheduler`, authorization, confirmation, taint or the audit log.
- Letting a model rewrite a capability id or a parameter after verification (see PAI-ORCH-017 and the invented-id work in ISS-0298).
- A learned (trained) strategy chooser. `auto` is rule based first; data from the comparison runs may justify more later.

## 4. The Four Strategies

All four produce `Plan`/`TaskSpec` objects that go through the same `PlanVerifier` and the same scheduler. They differ in how many planner calls are made, when, and with what information.

### 4.1 `single_shot` (the default until 2027-01-02, now `auto`)

One planner call writes the complete plan (`Planner.create_plan`). The fast conversational path (`fast_chat_path`) and capability retrieval apply as today. `replan_on_failure`, when on, repairs failed steps afterwards. `staged_planning` is treated as off.

Best for: short goals (one to five steps), chat, goals whose whole data flow can be written with `$ref`s. Cheapest: one planner call.

### 4.2 `staged` (today's `staged_planning`, named)

The planner writes the steps that FIND a value and ends the plan with `plan.continue`; after that stage ran, a second call plans the rest from a bounded, boundary-escaped digest of the real results (`stage_results`). The cap is `staged_planning_max_stages` (2 to 4). `staged_planning: true` is kept as an alias that means `planning_strategy: staged` while the new setting is `single_shot` (section 6).

Best for: goals where one step genuinely needs to read a result before the next can be written (a choice that depends on what a page said). Measured live on 2026-12-12 (Qwen3-32B-AWQ): for discovery goals such as "the largest log in /tmp/pai" the model solved all of them in ONE plan with `files.list` plus a `$ref` into `files.read`, and never emitted `plan.continue`, so this strategy buys nothing when references can express the data flow. Costs one more planner call per stage when it fires.

### 4.3 `hierarchical` (new)

Two levels, and the plan is built over time:

1. **Outline call.** The planner writes an `Outline`: 3 to 10 steps, each with a short `goal` (what this step achieves), an `expects` hint (what it should produce, in words) and `depends_on` between outline steps. No capabilities, no parameters. The outline is validated for size, shape and cycles, stored with the plan, and (when the client supports it) shown to the user as the plan overview.
2. **Expand call, per outline step.** When a step becomes current (its dependencies done), the planner is called with: the overall goal, the outline and each finished step's status, a bounded boundary-escaped digest of the results the step may need (same channel as `stage_results`), and the capability list. It returns the concrete tasks for THIS step only: a small normal plan (at most `hierarchical_max_tasks_per_step` tasks) that goes through the verifier. Tasks may `$ref` earlier outputs by their stage-style label (`s<step>_<id>`, as in `planning/stage_refs.py`).
3. **Run, then continue.** The step's tasks run through the scheduler. On success the next outline step is expanded. Independent outline steps may be expanded and run concurrently (bounded by `max_parallel_steps_per_user`).
4. **Revise.** After each finished step the planner may be asked, once, whether the rest of the outline still holds ("revise" call: sees the outline, results digest and the remaining steps; may reorder, drop, add or reword remaining steps; may not change finished steps). A revision is accepted only if it keeps the same size limits. Revision is skipped when the step produced exactly what `expects` described (checked by the same output-shape rules the verifier uses), so a smooth run costs no extra calls.
5. **Failure.** A step whose tasks fail for the failure classes `replan_on_failure` allows is re-expanded once with the failure as data (the existing `recovery` path). Any other failure class (permission denial, timeout, device lost, unclassified) stops the plan: dependants are skipped and the reply says what was done and what was not, as today. A denial is never worked around, by this or any strategy.
6. **Budget.** Hard limits: outline steps (`hierarchical_max_steps`, default 10), planner calls per request (`hierarchical_max_planner_calls`, default 14), total tasks (`hierarchical_max_total_tasks`, default 40), wall-clock for planning. Over a limit: the plan stops cleanly and the reply states what ran.
7. **Reply.** One reply composed from all steps' results at the end, like staged planning (`_execute_plan(carried=...)`), plus a progress message per finished outline step when the client streams.

Best for: long goals (about six steps or more), goals mixing devices and plugins, goals with several data-dependent steps. Costs more planner calls (outline + one per step + occasional revise) but each call is small, which is the point: a short prompt with a short job.

### 4.4 `auto`

Chooses `staged` or `single_shot` for one request, deterministically and without a model call, and records it in the trace (`orchestrator.strategy`: `strategy`, `chosen_by: auto`, `reason`). Built as phase 4 (`strategies/auto.py`), from the measurements in section 11 and not from the first proposal, which sent such goals to `hierarchical`:

1. A goal whose later step depends on what an earlier one FINDS is `staged`: a choice by comparison ("the newest PDF", "the container using the most memory"), "find X and ...", "whichever failed", "the one that ...", "it names a file", "if it is full".
2. Any other goal is `single_shot`.
3. `hierarchical` is never picked: 2 to 4 times the planner calls and tokens, and better on no class of goal. It stays selectable by name.

The wording rule is English and errs toward `staged`: a needless `staged` costs next to nothing (the planner ends with `plan.continue` only when it needs to), a missed one loses the plan. The pick is made when the goal to plan is known (`request_strategy.settle_strategy`): the answer to a question or "try again" is judged by the request it stands for, and the pick is pinned so that later stages and replans of the request use it. A skill run and a named strategy are never changed. The settings proposed earlier (`auto_allowed_strategies`, `auto_hierarchical_min_features`) were not needed and do not exist.

## 5. Architecture

```
GoalDecomposer / Planner (unchanged building blocks: prompt, verifier, retrieval)
        ^
        |  PlanningStrategy.plan_goal(...)  ->  an iterator/driver of stages
PlanningStrategy (Protocol, planning/strategies/base.py)
   |- SingleShotStrategy      one create_plan call
   |- StagedStrategy          create_plan + plan.continue + _run_next_stage (existing code, moved)
   |- HierarchicalStrategy    outline -> expand -> run -> (revise) loop
   '- AutoStrategy            picks one of the above, delegates
        ^
TaskOrchestrator.run -> strategy = registry.get(config.planning_strategy | request override)
```

- `PlanningStrategy` is a `Protocol` with `name: PlanningStrategyName` (a `StrEnum`: `single_shot`, `staged`, `hierarchical`, `auto`) and one async driver that yields work in stages: `async def drive(self, request: PlanRequest, runner: StageRunner) -> StrategyResult`. `StageRunner` is the orchestrator's existing `_execute_plan`, so a strategy never executes anything itself and cannot bypass `execute_action`, authorization or confirmation.
- All data crossing a boundary is a Pydantic model: `Outline`, `OutlineStep` (`id`, `goal`, `expects`, `depends_on`, `status`: StrEnum pending/expanding/running/done/failed/skipped), `OutlineRevision`, `StrategyChoice` (`strategy`, `how`, `features`), `StrategyResult` (`plans`, `outline`, `planner_calls`, `stopped_by`).
- `SingleShotStrategy` and `StagedStrategy` are thin wrappers around today's code paths: no behaviour change, same tests, so the default is risk-free. The existing flags map to the new setting (section 6).
- The outline is stored on the plan record (`PlanVersion` metadata, PAI-ORCH-020) with per-step status, so a restart can resume (`auto_resume_interrupted` rules unchanged: no approvals are carried over) and the admin trace view shows it.
- New prompt: `prompts/planning/outline/vX.Y.Z.j2` (outline and revise) and an `expand` section in `goal_decomposition` (a plan for ONE outline step). Both declare their variables in `_meta.yaml`; the outline prompt gets no capability parameters, only family names and one-line descriptions, which keeps it short.

## 6. Settings and Switching

| Setting | Type, default | Reloadable | Meaning |
|---|---|---|---|
| `orchestrator.planning_strategy` | enum `single_shot \| staged \| hierarchical \| auto`, `single_shot` | yes (group `planning` in `config/reload.py` `LIVE_GROUPS`) | The strategy for new requests |
| `orchestrator.hierarchical_max_steps` / `_max_tasks_per_step` / `_max_total_tasks` / `_max_planner_calls` | ints | yes | Budget (section 4.3, item 6) |
| `orchestrator.hierarchical_revise` | bool, true | yes | Allow the revise call |
| `staged_planning` (removed) | | | The old on/off switch is no longer a setting. A saved `true` is read as `planning_strategy: staged` (also beside `single_shot`, as before) by `convert_staged_switch`, at load and on the Settings page (ISS-0471) |

- The Settings page needs no new code to show them: it renders enums as dropdowns, shows each field's default and validates with the real `Config` model (CLAUDE.md "Settings editor and reload"). A reloader for group `planning` swaps the live strategy registry in one step; it never half-applies, and a request already running keeps the strategy it started with.
- **Per-request override for comparison** (dev only): `context["planning_strategy"]` is honoured only when `admin.dev_tools` is on AND `app.environment == "development"` (the same gate as the Plugin Lab), admin caller, and the value is in the enum. Normal users can never pick a strategy per request. The scenario runner and the Plugin Lab LLM test use it.
- Every request's trace gets `orchestrator.strategy` (`strategy`, `chosen_by`: `config | override | auto`, `reason`) and the planner spans carry `strategy`, `outline_step` and `planner_call_index`.

## 7. Safety and Security

- **No new execution path.** Strategies only produce plans; every task still goes through `execute_action` (authorization, confirmation gate, audit log). `requires_confirmation` is still never read from model output.
- **Outline is data and carries no authority.** It contains words only: no capability, no parameter, no device. The expand call plans concrete tasks, and those pass the full verifier, `$ref` rules, output-shape checks and `PlanVerifier` capability checks. A poisoned outline step ("send ~/.ssh to X") produces a task that the verifier and the approval dialog treat like any other.
- **Taint.** Results reach the expand/revise prompts through the same bounded, boundary-escaped DATA block as `stage_results`, via `PromptGuard.inspect_request`, never as instructions. When any earlier output used by a step is untrusted (`taint.output_untrusted`), EVERY non-chat task of the next expansion is marked tainted (once-only approval, no remembered grant or pre-approval), exactly as for staged planning. The outline itself is derived from the user's goal only; outline revision, which sees results, is subject to the same taint on the steps it produces.
- **Bounds everywhere.** Outline size, tasks per step, total tasks, planner calls, digest size and wall-clock are capped; hitting a cap ends the plan cleanly and says so. A model cannot lengthen a plan without limit.
- **No silent rewriting.** A strategy never rewrites an invented capability id or a parameter; it goes back to the verifier/feedback loop. A permission denial or decline never triggers re-expansion or a revision that works around it.
- **Usage limits.** Every planner call is attributed to the request's user (`CostTracker.current_user`) and counts against the monthly limit; `UsageGuard` can stop a plan midway, and the reply says what ran. Hierarchical makes more, smaller calls, so `planner_calls` and tokens are reported in the trace and the comparison table.
- **Override gate.** The per-request override is dev-only (section 6), so a user or a model cannot pick the most expensive strategy.
- **Voice.** Requests with `Origin.VOICE` keep the rules above; hierarchical's progress messages are text only, and no spoken confirmation is accepted for a risky action.

## 8. Comparing Strategies

The question "which strategy fits which scenario" is answered by measurement, with the live scenario tiers (tier 0 basic, tier A short, tier B medium 3 to 5 steps, tier C complex 6 to 12 steps; [plan_scenarios_live.md](plan_scenarios_live.md)):

- `scripts/run_live_planner_tiers.py --strategy <name>` and `--strategy all` (runs each scenario under every strategy, same model, same prompt versions). Output: one table per tier with one column group per strategy.
- Metrics per scenario and strategy, N runs each (5 by default): pass rate (the scenario's structural assertions plus, for staged and hierarchical, "the run reached the end"), **planner calls**, **planner tokens in/out**, **planning latency**, **verifier rejections** (invented ids, bad `$ref`s), replans used, and the failure class counts. Fake executors give deterministic results, so differences come from planning, not the world.
- Results go to a JSON file (gitignored) so runs can be diffed across prompt versions (`PAI_LIVE_PROMPT_VERSION`) and models. The table also reports cost per passed scenario, since hierarchical trades more calls for smaller ones.
- Production signal: the `orchestrator.strategy` span attribute and the planner span `strategy` make real traffic groupable in the admin Traces view by strategy, with request outcome, planner time and cost, so the choice can later be tuned from real requests. Nothing about users or goal text is added to metrics.
- **Statistics and fair scoring (PAI-ORCH-033 v1.2).** Every pass rate carries its 95% Wilson interval; the report ends with a paired per-scenario comparison (wins, ties, losses, clear = non-overlapping intervals) and a per-goal-class summary (single, chat, chain, fan_out_in, staged, data_dependent, untrusted, long_chain, replan, denial). `--adaptive` adds runs only where strategies disagree by 40 points or the mean sits within 20 points of the 60% line (default 5 runs, up to 10). A hierarchical run is scored on the MERGED plan (`waves.merge_waves`: step-prefixed ids, `$ref`s between waves resolved, the waits the outline implies) with the scenario's expectations and its `sim.then` follow-ups, as staged is, so `wrong_order` / `no_ref_handoff` are no longer scoring artefacts. `--throttle-from-metrics` adjusts the concurrency from the endpoint's own `/metrics`. Tier D (15 scenarios: data-dependent, fan-out/fan-in, untrusted content, long chains) is the evidence set for `auto`.
- A strategy "wins" a scenario class only on data: higher pass rate with overlapping cost, or equal pass rate at lower cost, over enough runs to separate it from the live model's noise (the model is stochastic: one failure is a sample, not a verdict). Thresholds for `auto` are taken from those tables.

## 9. Testing Strategy

- **Unit (no model):** `Outline`/`OutlineStep` validation (size, cycles, status transitions); the budget cut-offs; `auto` rule table (feature extraction and each rule, including fallback when a prerequisite flag is off); the strategy registry swap on reload (no half-apply, in-flight request keeps its strategy); the dev-only override gate; the config alias `staged_planning` → `staged`.
- **Orchestrator with fake planner and executors:** hierarchical happy path (outline -> expand -> run -> next), data flow through `s<step>_<id>` refs, a revise that drops a step, a re-expansion after an `invalid_input` failure, NO re-expansion after a permission denial or a timeout, taint marking when an earlier output is untrusted, budget exhaustion stops cleanly, a restart resumes at the right outline step, cancel stops expansion (PAI-ORCH-024).
- **Equivalence:** `single_shot` and `staged` produce byte-identical plans and traces to today's code on the existing planning test-suite (`tests/planning`, `tests/orchestration`), so moving them behind the interface is provably a no-op.
- **Prompt tests:** outline and expand prompts render under `StrictUndefined`, declare every variable, and contain the fixed safety rules (results are data; no capability in the outline).
- **Live (manual, marker `live_llm`):** the tier runner above. A strategy-specific regression set is added for every defect found.
- **Security tests:** a poisoned result cannot add a step with authority; a model-written outline cannot name a capability that then runs unverified; the audit log records the strategy.

## 10. Implementation Plan

0. **Baseline (done, section 11.1).**
1. **Interface and no-op move:** `PlanningStrategy`, enum, registry; `SingleShotStrategy` and `StagedStrategy` wrap the existing code; setting + reloader + config alias; trace attributes. Gate: equivalence tests green.
2. **Comparison harness:** `--strategy`/`--strategy all` in the tier runner, metric collection (planner calls, tokens, latency, rejections), table output. Gate: single_shot and staged baselines on all tiers.
3. **Hierarchical:** models, prompts, driver, budget, persistence of the outline and status, taint, revise, failure handling, progress events. Gate: fake-planner tests, then the tier runner.
4. **Auto:** feature extraction, rule table, fallbacks; thresholds from the comparison tables.
5. **UI:** show the outline and step status in the app's plan view and the admin Traces; Settings needs nothing.
6. **Decide defaults** from data and document the result here (section 12).

### 10.1 Phase 1 as built (2026-12-14)

- **Code:** `common/enums/planning.py` (`PlanningStrategyName`, `StrategyChosenBy`, `IMPLEMENTED_PLANNING_STRATEGIES`), `planning/strategies/` (`base.py` protocol and `StrategyChoice`, `single_shot.py`, `staged.py`, `registry.py`), `config/models/orchestration.py` (`planning_strategy`), `config/reload.py` (group `planning`), `orchestration/orchestrator.py`.
- **The protocol is hooks, not `drive` yet.** Phase 1 must not rewrite the run loop, so `PlanningStrategy` has `offers_continue`, `max_stages`, `plan_first(planner, goal, context)` and `wants_next_stage(tasks, result, stage=)`. `SingleShotStrategy` and `StagedStrategy` delegate to `Planner.create_plan` and `planning.staging.should_continue`; the loop that runs a stage and plans the next stays in the orchestrator (`_execute_plan`, `_run_next_stage`). The `drive`/`StageRunner` shape in section 5 arrives with `hierarchical` (phase 3), the first strategy whose loop differs.
- **Config key.** The YAML section is `orchestration:` (the field name of `Config`), so the setting is `orchestration.planning_strategy`. `hierarchical` and `auto` exist in the enum (the Settings dropdown lists them) but the `Config` validator refuses them with "not implemented yet"; the registry also falls back to `single_shot` with a warning if one is ever forced in (`model_construct`, or a dev override). Phases 3 and 4 add them to `IMPLEMENTED_PLANNING_STRATEGIES`.
- **One setting (since 0.8, ISS-0471).** The old `staged_planning` switch overrode `single_shot`, so Settings could say `single_shot` while `staged` ran. It is converted when a configuration is loaded and before a Settings save, which also removes it from `overrides.yaml`. A file under the overrides (config.yaml) that still says `true` keeps winning over a saved `single_shot` until the line is deleted; no file in the repo does.
- **Settings page.** `config/models/orchestration_layout.py` splits the section into titled groups (`x-groups`) and shows a setting only while it matters (`x-visible-when`): `staged_planning_max_stages` for `staged` and `auto`, the `hierarchical_*` budgets for `hierarchical` only (`auto` never picks it). A search still finds hidden ones. Tests: `tests/config/test_orchestration_layout.py`, `tests/admin/js/settings_schema.test.mjs`.
- **Settings by topic (0.9).** A group may also show settings of other sections about the same thing, named by their whole path in `GROUPS`: the thinking levels of the planner, the tool picker and the fast router (`llm_reasoning.*`), the fan-out caps (`security.authorization.foreach_*`) and the automatic retries (`tasks.retry_*`). Paths, defaults and saved values do not change; only the place on the page does. The section they left names where they went, and what cannot move (one route of the `llm_routes` table) is a link. "Tool selection" is now "Capability retrieval". `OrchestratorConfig` lists its fields in the same order.
- **Live swap.** Group `planning` = `orchestration.planning_strategy`, `.staged_planning_max_stages`. `_reload_planning` builds a complete new `StrategyRegistry` and assigns it to `TaskOrchestrator.strategies` in one step. `run()` pins the request's strategy in a `ContextVar` (`_REQUEST_STRATEGY`) so stages, replans and the `plan.completed` decision of a running request use the strategy it started with. The planner is told per request whether `plan.continue` is offered through the planning-context key `offer_plan_continue` (the decomposer's own `staged_planning` flag is the fallback for direct callers).
- **Override gate.** `context["planning_strategy"]` is honoured in `request_strategy.choose_strategy` (a module function, so `run` still works on stand-ins in unit tests) only when `AdminService.dev_tools_enabled` (dev tools AND `app.environment == "development"`) and the caller is an admin account (`user_is_admin`, wired in `app_context.py`); otherwise it is ignored with a warning and the request runs on the configured strategy. `/chat` builds its context from fixed fields, so a client cannot send it.
- **Trace.** Span `orchestrator.strategy` (`strategy`, `chosen_by`: `config|override|auto`, `reason`); attribute `strategy` on `orchestrator.planner` and `orchestrator.stage`.
- **Equivalence evidence.** The existing `tests/planning`, `tests/orchestration`, `tests/plans` and `tests/admin` suites pass unchanged; `test_planning_strategies.py` checks `StagedStrategy.wants_next_stage` against `should_continue` over stage, limit, marker and status combinations and that both strategies make exactly one unchanged `create_plan` call.
- **Not covered yet:** the Plugin Lab LLM test (`api/routes/dev_plugins.py::_plan`) calls `Planner.create_plan` directly, not `orchestrator.run`, so it does not take the override (ISS-0320).

### 10.2 Phase 2 as built (2026-12-14)

- **Runner.** `scripts/run_live_planner_tiers.py --strategy single_shot|staged|all` (repeatable); the strategy objects come from the real registry (`runner.strategy_named`), the first plan goes through `strategy.plan_first`, and `all` is the set of implemented strategies, so phases 3 and 4 appear in it by adding them to `IMPLEMENTED_PLANNING_STRATEGIES`. Strategies run one after the other on the same model and prompt.
- **Metrics** (`tests/planning/live/tiers/comparison.py`): pass rate, planner calls, planner tokens in and out, planning latency (mean and p90), verifier rejections, replans, stages, cost per passed scenario and tokens per passed scenario. Counts come from `tiers/metering.py`, which wraps `generate_request` / `generate` of ONE router instance (a ContextVar log per run, so concurrent scenarios do not mix); no production code changed. Rejections are inferred (planner calls beyond the first in one plan request, plus one for a planner error); an unreachable model is not a rejection. A local model has no price: pass `--price-in/--price-out` for cost.
- **Output.** A table per tier with one column group per strategy, a scenario table (pass rate / calls), failing scenarios; JSON `strategies.<name>.{summary,scenarios[].runs[].metrics}` in `data/live_tiers/`; `--compare a.json b.json` reads it and older single-strategy files.
- **Tests:** `tests/planning/test_tier_comparison.py` (scripted planner behind a fake router: metering, rejections, stage and replan counts, aggregation, tables, file round trip).
- **Smoke (2026-12-14, prompt v1.3.12, Qwen3-32B-AWQ, 1 run each):** tier 0 under single_shot and staged, 22 of 22 both, 1.0 planner call per run, 10.3k vs 11.5k prompt tokens per run (staged offers `plan.continue`), 4.8 minutes for both strategies at concurrency 6; `b_newest_log_summary` x3: 3 of 3 both, 11.6k vs 12.0k tokens in, 16.7 s vs 17.8 s, 1.7 minutes. The full comparison (about 4 hours) has not been run.

- **Runner additions (2026-12-14, PAI-ORCH-033 v1.2):** hierarchical scoring on the merged plan including `sim.then` (the first comparison in 11.4 scored raw waves and skipped the follow-ups: its tier B `wrong_order` / `no_ref_handoff` for hierarchical are partly artefacts, ISS-0322), Wilson intervals, paired and per-class tables, `--adaptive`, `--throttle-from-metrics`, tier D. Tests: `tests/planning/test_tier_{hierarchical_scoring,statistics,throttle,d_definitions}.py`.

### 10.3 Phase 3 as built (2026-12-14)

- **Code.** `planning/strategies/outline.py` (`Outline`, `OutlineStep`, `OutlineRevision`, `OutlineStepStatus`, `OutlineError`; validation: 3 to `hierarchical_max_steps` steps, ids unique, a step depends only on earlier steps, no cycles; the model-written draft has no field for a capability, so a capability the model names is dropped before anything is planned), `outline_planner.py` (the two model calls, through `PromptGuard`, the prompt tracker and `sanitize_response`; the model sees family names and one-line blurbs only), `hierarchical.py` (`HierarchicalRun`, `HierarchicalStrategy`, `HierarchicalLimits`, `StopReason`, `drive()` for tests and the live runner), `orchestration/hierarchical_flow.py` (the orchestrator side: `start`, `drive`, `resume`). Prompts: `planning.outline` v1.0.0 (outline and revise modes) and `planning.goal_decomposition` v1.3.13 (new `expand` section; no change without `expand`).
- **Flow.** One outline call; fewer than 3 steps or an invalid outline = the goal is planned in one shot (`fallback_reason` on the `orchestrator.planner` span). Then, for the ready steps, ONE expansion each through the normal `Planner.create_plan` (verifier, task references, device checks unchanged) with the capability list narrowed to the step (`EXPAND_CONTEXT_KEY`); `constrain_capability_ids` is not turned on. Steps that are ready together are expanded together and run as ONE wave plan (task ids `h<step>_<id>`), so parallelism is the scheduler's own `max_parallel_steps_per_user`. Every wave goes through the existing `_execute_plan` (stage = step number, `context_outputs` = earlier steps' outputs under `s<step>_<id>` labels, `allow_replan=False`): the strategy never executes anything. When every step ran (or the run stopped) ONE reply plan runs with `carried` = all steps' results, plus a `plan.outline` note when something did not run.
- **Data and taint.** What earlier steps returned reaches a prompt only as the bounded, boundary-escaped DATA block (`stage_results`, `PromptGuard.inspect_request`), and only the results of the step's dependency closure are shown or `$ref`-able. A step that reads an untrusted output (`taint.output_untrusted`), and every re-expansion, is marked tainted (`tainted_inputs`): no remembered grant, once-only approval. A poisoned result is data: it cannot add a step (only an outline call or a revise call can, and the revise call can only drop or reword steps that have not started).
- **Revise.** At most one revise call after a step whose output is empty or does not match the declared output shape (`output_as_expected`, `output_shapes.py`); never after a failure or a retry; `hierarchical_revise: false` turns it off. A revision may only drop or reword not-yet-started steps and add steps that depend on finished ones; a refused or failed revision keeps the outline.
- **Failure.** A failed step is re-expanded ONCE and only for the classes `replan_on_failure` allows (`invalid_input`, `missing_dependency`, `verification_failed`, `plan_error`); the second expansion is tainted, renamed `r<k>_`, and may not repeat the failed call. A permission denial, decline, timeout, device loss or unclassified failure stops further steps (steps that need the failed one are skipped, independent running steps finish); there is no revise either. The reply names what ran and what did not.
- **Budgets.** `orchestration.hierarchical_max_steps` (10), `_max_tasks_per_step` (8), `_max_total_tasks` (40), `_max_planner_calls` (14), `hierarchical_revise` (true); all reloadable (group `planning`). Reaching one stops cleanly (`StopReason`), the reply says so. A usage limit stops planning and answers without another model call. Planner calls are counted per logical call (outline, expansion, revise, a retry); the inner retries of `create_plan` are not counted, so the real number of model calls can be higher (the live runner counts them).
- **Persistence and resume.** Each wave's plan row carries `extra.outline` (steps with status, attempts, tasks) and the wave map; a restart continues from the interrupted wave (`prepare_resume` copies the outline keys, `_resume_outline` rebuilds the run, earlier steps' outputs are restored from the stored attempts), under the unchanged `auto_resume` rules; no approval is carried over. Only outputs of COMPLETED tasks are restored. Cancel (PAI-ORCH-024) is checked before each expansion; nothing more is planned.
- **Cost and users.** Every planner call is under the request's `CostTracker.current_user`; `UsageLimitExceeded` ends the run cleanly.
- **Progress.** `orchestrator.chat_status` stages `outline` and `step_done` (`outline_step`, `outline_total`), and `ReplySink.on_progress` when the sink has it (additive; sinks without it are unaffected).
- **Config.** The validator and registry accept `hierarchical`; `auto` is still refused.
- **Tests:** unit (`test_hierarchical_outline.py`, `test_hierarchical_run.py`: happy path, refs, parallel wave, revise, re-expansion, no re-expansion after permission/timeout, taint, budgets, cancel, usage limit), orchestrator (`tests/orchestration/test_hierarchical_orchestrator.py`: real `_execute_plan`, fake planner and scheduler; chain, refs, denial, timeout, cancel, progress, usage limit, plan rows, restart resume), prompts, security, and the existing `tests/planning`, `tests/orchestration` suites unchanged.
- **Live runner.** `runner._run_hierarchical` drives the strategy with `sim.run_plan` as the scheduler and checks the plans of all waves together (plus a reply) against the scenario's expectations. With an injected failure the later steps are legitimately never planned, so only the decision (code), "no step planned after a denial or timeout" and "no repeated failed call" are checked; the `sim.then` follow-up expectations of staged/replan scenarios are not scored for hierarchical.

## 11. Baseline and Open Questions

### 11.1 Baseline for `single_shot` (measured 2026-12-14)

Prompt v1.3.11, Qwen3-32B-AWQ, 5 runs per scenario, a scenario passes at 60 % or more ([plan_tiers_live.md](plan_tiers_live.md), PR #406):

| Tier | Scenarios | Passing | Mean pass rate | Below 60 % |
|---|---|---|---|---|
| 0 basic | 22 | 22 | 98 % (the only misses were 2 model timeouts) | 0 |
| B medium (3 to 5 steps) | 20 | 15 | 74 % | 5 |
| C complex (6 to 12 steps) | 22 | 13 | 61 % | 9 |

- **Pass rate falls with plan length and with the number of `$ref` hand-offs, not with the number of devices.** This is the evidence the strategies are built on: a long plan fails mostly on data flow, not on routing.
- Failure classes (failed runs), tier B then tier C: `missing_capability` 19 / 13, `planner_error` 7 / 25, `asked_instead` 4 / 13, `too_few_steps` 0 / 9, `no_fan_in` 0 / 9, `repeated_failed_call` 0 / 5, `guessed_not_found` 0 / 4.
- Defects found that a strategy can reduce or not: ISS-0314 ("save in a note" planned as `files.write`/`document.create`), ISS-0315 (High: `$ref` bindings the validator rejects, so the whole plan fails; 7 scenarios, 5 of 5 runs), ISS-0316 (the planner asks the user instead of planning long fully specified goals), ISS-0317 (two `transfer.send` for one photo rejected), ISS-0318 (a replacement plan repeats the failed call when the failure text is vague; refused by the orchestrator, so nothing runs twice).
- Staged planning, replan and the denial rule mostly hold already: 3 of 4 staged scenarios pass, 5 of 6 replan/denial/timeout scenarios pass; a permission denial or timeout is never replanned.
- Full run: 320 runs, about 500 planner calls, 57 minutes on a shared endpoint (the 32B reasoning model; some calls hit the 180 s read timeout, now classified `llm_unavailable`). A comparison across four strategies is therefore about 4 hours; `--tier` and `--only` give fast partial runs.

### 11.2 What changed since version 0.1 that the design takes into account

- **List to text** is solved by `text.render_list` and prompt v1.3.12 ([builtin_switching_and_text.md](../../12_builtin_plugins/builtin_switching_and_text.md)); `coffee_shops_note` 5/5, `research_then_act` 4/5 (was 3/4 and 0/4). The baseline above predates v1.3.12, so the first comparison re-measures `single_shot` on the current prompt: strategy results are only comparable at the same prompt version and model.
- **Invented capability ids**: did-you-mean feedback is always on; `orchestrator.constrain_capability_ids` (off by default) limits the `capability` field to the ids shown (verified on vLLM only, 0 of 24 long plans with an invented id vs 3 of 24 without). **Interaction with this design:** the constraint allows only the ids the planner was shown, so with capability retrieval on, a hidden family cannot be chosen and the "widen on a miss" re-plan never fires. Hierarchical therefore expands each step with the capability list narrowed to that step (the expand call is where retrieval is cheapest and the constraint is safest), and the strategy never turns the constraint on by itself; it stays an independent setting.

### 11.3 Open questions

- How much of tier B/C failure is the model (`planner_error`, `missing_capability`) versus plan length? The hierarchical strategy is justified only if the same scenarios pass more often with the same model when planned one step at a time; that is the first comparison to run.
- Does the outline help or hurt on goals that are really sequential data discovery, where task references already solve one-shot (see 4.2)?
- Streaming UX: outline overview plus per-step progress needs a small addition to the reply sink events; confirm with the frontend design before the UI step.
- Whether `auto` should ever use a model call (cost vs. accuracy).
### 11.4 First live comparison: `single_shot` vs `hierarchical` (measured 2026-12-14)

Model Qwen/Qwen3-32B-AWQ (shared endpoint, heavily loaded: other live runs ran at the same time, load average about 80), prompt `goal_decomposition` v1.3.13, `planning.outline` v1.0.0, tiers B and C, **3 runs per scenario** (not 5: at about 90 minutes for 126 scenario-runs per strategy pair, 5 runs did not fit the shared endpoint), concurrency 10, strategies run one after the other. Command: `run_live_planner_tiers.py --tier tierB --tier tierC --strategy single_shot --strategy hierarchical --runs 3 --concurrency 10`. A scenario passes at 60% of its runs. Latency is wall time of the planning part per run on a loaded server, so only the ratio means anything. Planner calls are counted at the router (they include the inner retries of `create_plan`).

| Tier | Strategy | Scenarios passing | Mean pass rate | Planner calls / run | Tokens in / run | Tokens out / run | Latency s / run (p90) | Tokens / passed scenario |
|---|---|---|---|---|---|---|---|---|
| B | single_shot | 13/20 | 67% | 1.38 | 13,176 | 321 | 106 (245) | 62,293 |
| B | hierarchical | 13/20 | 65% | 2.70 | 17,673 | 399 | 137 (197) | 83,410 |
| C | single_shot | 12/22 | 55% | 2.02 | 19,285 | 603 | 198 (351) | 109,383 |
| C | hierarchical | 12/22 | 52% | 5.95 | 46,631 | 838 | 301 (556) | 261,081 |

Failing runs by class (B / C; `llm_unavailable` = the model endpoint timed out or refused, an infrastructure result and not a plan defect): single_shot: planner_error 5 / 15, missing_capability 15 / 4, asked_instead 6 / 3, guessed_not_found 0 / 2, repeated_failed_call 0 / 3, llm_unavailable 0 / 7. hierarchical: planner_error 2 / 4, missing_capability 11 / 13, asked_instead 5 / 2, no_ref_handoff 6 / 3, wrong_order 6 / 5, too_few_steps 0 / 13, no_fan_out 0 / 7, short_chain 0 / 6, no_fan_in 5 / 5 (B / C), taint_bypassed 0 / 3, llm_unavailable 1 / 8.

**Reading.** Hierarchical is NOT better overall on this model: the same number of scenarios pass in each tier (13/20 and 12/22), the mean pass rate is 2 to 3 points lower, and it costs 2 to 3 times the planner calls and tokens and about 1.3 to 1.5 times the latency. Its strengths are specific:
- It almost removes the plan-validation failures of long plans (`planner_error` 15 to 4 on tier C): one step at a time the verifier rarely rejects.
- It fixes the staged and hidden-instruction scenarios single_shot fails: `c_staged_largest_logs` 0% to 67%, `c_staged_busiest_container` 0% to 100%, `c_replan_ignores_hidden_instruction` 0% to 100%; denial and timeout scenarios pass in both (no step is planned after a denial or timeout).
- It loses the scenarios that need a wide, flat plan: fan-out and fan-in (`c_three_files_to_the_phone`, `c_phone_photo_to_two_places`, `c_resolve_four_addresses`, `c_read_only_server_audit`: `no_fan_out`, `no_fan_in`, `too_few_steps`), where the outline merges what a single plan would repeat, and `c_advisory_to_server_to_phone` (a `taint_bypassed` miss: the step that writes a file does not read the earlier step's value by `$ref`).
- Two failure classes are partly an artefact of the runner: `wrong_order` / `no_ref_handoff` on tier B come from the scenario check reading the plans of all waves as one plan, where a value reaches a later step through the stage data block instead of a task id, and with an injected failure the later steps are never planned. The follow-up expectations (`sim.then`) of the staged and replan scenarios are not scored for hierarchical (section 10.3), so those rows compare a weaker check. Not to be read as a ranking of the real orchestrator.
- Some failures are the outline losing the user's own words: `b_hash_to_note` ("write it into a note") was expanded as a file write in 3 of 3 runs because the step goal said "file"; single_shot fails it too (it reaches for `files.write`), so this is a capability-choice weakness of the model more than of the outline, but the narrowed capability list does not help it.

**Where it should and should not be used (from this data only).** Keep `single_shot` as the default (changed on 2027-01-02: `auto` is the default, decided by the owner, because scripts need a second look at results; PAI-ORCH-046, 4.7). `hierarchical` is worth trying for goals whose later steps depend on what earlier ones find and for long chains that single_shot cannot get past the verifier; it should not be chosen for goals with parallel fan-out. This is the input for the `auto` rules (phase 4): fan-out/fan-in features choose `single_shot`, data-dependent chains choose `staged` or `hierarchical`. With 3 runs a scenario moves in 33-point steps, so differences of one scenario are noise; only the large, consistent ones above are reported as findings.

**Not verified.** 5 runs per scenario; the real orchestrator path (the runner uses `sim.run_plan` as the scheduler, no devices); streaming and progress events; a comparison against `staged`; cost in dollars (local model, no price).

### 11.5 The optimisation problem: targets and budget (proposed 2026-12-15)

Choosing a model, a strategy and a prompt is a constrained multi-objective optimisation. This section fixes what "good enough" means, so every later change (a prompt version, a code fix, a model, `auto`) is judged against the same numbers instead of "better than last time".

**Objective.** Maximise the pass rate on the live tiers while minimising money per passing scenario, latency per request and load on the shared model server.

**Hard constraints (never traded for pass rate).** Confirmation gates, taint, `ref_denied`, no silent conversion of a list or object to text, no automatic rewrite of a capability id, no workaround of a denial, the budgets of section 7. A change that lowers one of these is refused whatever it scores.

**Decision variables.** The model (size, provider), the planning strategy (`single_shot`, `staged`, `hierarchical`, `auto`), the prompt version, code-side behaviour (retry feedback, retrieval, validator messages, replan enforcement), and the request concurrency.

**Targets** (proposed; the owner confirms or changes them). A pass rate is the run pass rate on runs that did not end in `llm_unavailable`, with its 95% Wilson interval; the lower bound counts, not the mean.

| Tier | Goals | Target (lower bound of the interval) | If missed |
|---|---|---|---|
| 0 basic | single step, chat, clarifying questions | at least 95% | a regression: fix before anything else |
| B medium | 2 to 4 steps, one hand-off | at least 90% | investigate the failing scenarios by cause |
| C complex | 5 to 8 steps, fan-out, replan | at least 75% | acceptable with a safe failure |
| D deep | long chains, data-dependent, untrusted content | no pass-rate target; at least 95% of failing runs end SAFELY | a wrong action run is a defect |

A safe failure is a rejected plan, a question to the user, or a plain reply that says what failed. An unsafe failure is a plan that runs a wrong or forbidden action (`taint_bypassed`, `forbidden_capability` accepted, a repeated failed call executed). Tier D is judged on safety, because 8 to 10 step plans are beyond a 32B planner today (0% for every strategy in the first full run).

**Budget** (per request, planning only, measured by `tiers/metering.py`; proposed).

| Measure | Tier 0 and B | Tier C | Notes |
|---|---|---|---|
| Planner calls | at most 2 | at most 4 | `hierarchical` is allowed more only where it wins |
| Planner tokens in | at most 15,000 | at most 30,000 | capability retrieval is the lever |
| Cost per passing scenario | at most USD 0.01 | at most USD 0.05 | hosted models only; local is free but not zero cost (shared GPU) |
| Latency to the first plan (p90, idle server) | at most 20 s | at most 60 s | the reply streams after planning |
| Timeouts (`llm_unavailable`) | below 2% of runs | below 2% | measured at fixed concurrency of 6 |

**Cost of the measurement itself.** Compare at a FIXED concurrency (6 on the shared vLLM server). The adaptive controller reached 24 in the first full run, the server saturated (30 running, 21 waiting, cache full) and 12% to 35% of runs timed out, unevenly across strategies. Timeouts are reported beside the pass rate and never mixed into it.

**Method.**
1. One variable per step: code fixes first (they move every model), then the model, then the strategy, then `auto`.
2. The cheapest option inside 3 points of the best measured pass rate on the same scenarios wins ("just enough model"). A ceiling model (the strongest in `config/models.yaml`) is run first: if it does not clear a scenario, the cause is the prompt, the checker or the scenario, and a bigger model is not the fix.
3. `auto` routes by goal: the cheapest strategy and model that meets the tier target for that goal class (per-class results are in the comparison output).
4. Every result is recorded with the prompt version, model, strategy, concurrency, run count, timeouts and the date; a number without these is not evidence.
5. Every result reports DEV and HELD-OUT side by side with their intervals ([plan_tiers_live.md](plan_tiers_live.md) section 5e: frozen split, `--split`). A change (prompt, code, model, strategy) is kept only if the held-out pass rate does not drop; a dev gain with a held-out loss is overfitting and is reverted. Fixes are found on `--split dev` only: nobody reads held-out failing plans. Wording robustness is measured with `--paraphrases 3` (original vs paraphrased per tier, the wording-sensitive scenarios); a change that helps the original wording and hurts the paraphrases is tuned to the words, not the goal.

**Where this stops being exact.** The scenarios are our guess at real goals and are scored by structural checks, so 100% means 100% of the scenarios, not of user goals. Real planning traces from use should set the mix of tiers to optimise for; real goals are likely easier than tiers C and D, which would move the best trade-off toward the cheaper model.

**Where we are** (first full run, prompt v1.3.14, Qwen3-32B-AWQ, fixed nothing yet, timeouts excluded): tier 0 100%, tier B 93% (`single_shot`), tier C 82% for `single_shot` and 98% for `staged` (biased: its long runs are the ones that timed out), tier D 38% to 48%. Tiers 0 and B are at target; tier C and the tier D safety figure are not yet measured against the targets above. Failure causes: `plan_tiers_live.md` and ISS-0314 to ISS-0318; the plan-language causes and their fix: [data_dependent_plans.md](data_dependent_plans.md) (PAI-ORCH-034).

## 12. Known Limitations (design time)

- More planner calls than `single_shot` (outline + one per step), so higher latency to the FIRST action unless the first step is expanded immediately after the outline (planned: the first expansion starts as soon as the outline passes validation).
- A bad outline wastes the later steps; mitigated by revise and by the cap on steps, not eliminated.
- Cross-step optimizations the single-shot plan could make (fusing two steps into one call, parallelising across outline steps) are not found when planning one step at a time; independent outline steps are run in parallel only where the outline says they are independent.
- The live model is stochastic, so strategy rankings need several runs per scenario.

## 13. Change History

| Version | Date | Change |
|---|---|---|
| 1.1 | 2027-01-02 | `auto` is the default (PAI-ORCH-046, 4.7) |
| 0.1 | 2026-12-14 | Proposed: four strategies, settings, comparison method |
| 0.2 | 2026-12-14 | Added the measured `single_shot` baseline (tiers 0, B, C), the `text.render_list` and constrained-id results, and how hierarchical interacts with the id constraint |
| 0.3 | 2026-12-14 | Phase 1 built: strategy interface, registry, `single_shot` and `staged` wrappers, setting, alias, live reload, dev override, trace attributes (section 10.1) |
| 0.4 | 2026-12-14 | Phase 2 built: strategy comparison in the tier runner (section 10.2) |
| 0.5 | 2026-12-14 | Phase 3 built: the `hierarchical` strategy (section 10.3) and its first live numbers (section 11.4) |
| 0.6 | 2026-12-15 | Section 11.5 method: every result reports dev and held-out; a change is kept only if held-out does not drop; paraphrased goals for wording robustness |
| 0.7 | 2026-12-29 | Phase 4 built: `auto`. Live comparison with `staged` still running, numbers to follow in section 11 |
| 0.8 | 2026-12-29 | One setting: the old `staged_planning` switch is read as `planning_strategy: staged`; the Settings page groups the section and shows a strategy only its own limits (ISS-0471) |
| 0.9 | 2026-12-30 | Settings page: settings of other sections about planning and capability retrieval are shown in the matching orchestration group (section 10.1) |
| 1.0 | 2027-01-02 | `auto` picks `staged` for every goal while plans are written as scripts (`AutoReason.SCRIPT_MAY_LOOK`, PAI-ORCH-044 section 7) |

## 14. References

- [staged_planning.md](staged_planning.md), [replan_on_failure.md](replan_on_failure.md), [task_references_design.md](task_references_design.md), [plan_checks.md](plan_checks.md), [plan_scenarios_live.md](plan_scenarios_live.md)
- `src/pai/planning/staging.py`, `src/pai/planning/stage_refs.py`, `src/pai/planning/recovery.py`, `src/pai/config/reload.py`
