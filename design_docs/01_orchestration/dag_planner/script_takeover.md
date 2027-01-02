# Scripts, the Assistant Stages, and Removing What Is No Longer Needed

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-046 |
| Title | Scripts together with the assistant stages; switching over; removal |
| Module | [01 Orchestration](../README.md) |
| Status | Draft |
| Implementation status | P9 part 1 is built: the comparison by what is done in the end, and the switch for the fallback (4.3, 4.4). **Scripts are the default since 2027-01-02 by the owner's decision (4.6)**, without the run on the production model that 4.2 asks for. P10 waits for 5.2 |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.7 |
| Phases | P0, P9 and P10 of [script_plans.md](script_plans.md) (PAI-ORCH-042) |
| Related | [assistant_direction.md](../assistant_direction.md) (PAI-ORCH-040), [intelligent_executor.md](../execution_engine/intelligent_executor.md) (PAI-ORCH-039), [tool_search.md](tool_search.md) (PAI-ORCH-041), [situation.md](../../05_memory_and_context/situation.md) (PAI-MEM-013), [repair_lessons.md](../../05_memory_and_context/repair_lessons.md) (PAI-MEM-014), [suggestions.md](../../11_agents_and_automation/suggestions.md) (PAI-AGT-008) |

## 2. How the Two Plans Fit Together

Scripts change **how a plan is written**. The assistant stages change **what PAI knows before, does during and learns after** a plan. None of their fixed decisions contradict each other. They meet at these points:

| Stage | Meeting point | Rule |
|---|---|---|
| T1 tool search before "I can't" | A script that only prints a refusal compiles to today's reply, so T1 sees it as it is | Nothing extra. T1 and P2 change the same function (`decompose`): the second builds on the first |
| T2 the planner asks for a tool | The answer `find_tools("...")` instead of a script | Same meaning, same limits and same "not shown" line as PAI-ORCH-041, 5.4. One implementation |
| E1 step repair | The corrected call's result is stored under the call, so later replays use it | The three rules below |
| E2 simulated devices | Exactly what P3 needs to check values and not just tools | One simulated world for both. Whoever is first builds it: `tests/planning/live/execution/world.py` |
| E3 look first | A first script with looks only, ending in `more(...)` | P6. If P6 is built first, E3 does not need `strategies/explore.py` |
| S1, S2 situation | The block goes after the tool list, before the goal | A field of `PlanningInputs`; same text for both languages |
| R1 to R4 lessons and names | Hints name tools | Written with the script's names (`server.docker.ps`) by the table of PAI-ORCH-044, 4.2. A lesson itself stores capability ids, so it is valid for both |
| A1 to A4 suggestions | An accepted offer is an ordinary request | Nothing. An event rule (A4) may later run a scheduled script; not part of either plan |

**Step repair with scripts (E1):**

1. A call inside `try` is not repaired. The script says itself what to do when it fails.
2. A round of a loop is not repaired, like an item of `foreach`.
3. After a repair the printed text is not used as the reply; `chat.reply` writes it and names the replaced value (E7 of PAI-ORCH-039). The script may have printed the old one.

## 3. Order

The owner decided on 2026-12-31 to build scripts now. P0 no longer decides **whether** to build; its numbers and those of P9 decide whether scripts become the default.

| Step | Script phase | Assistant phase that fits beside it | Why |
|---|---|---|---|
| 1 | P1 language and interpreter | T1, S1, R1 or A1 | P1 is a package of its own; no shared code |
| 2 | P2 catalogue, checks, prompt | T1 before or after, not at the same time | Same function |
| 3 | P3 straight scripts run | The simulated devices of E2 | Shared test world |
| 4 | | E1 step repair | Both change `run_one`; E1 is easier on top of P3's `prepare` |
| 5 | P4 conditions, loops that read | E2 measuring | |
| 6 | P5 loops that change, one question | S2 | |
| 7 | P6 going on with a script | E3 look first, T2 | One mechanism |
| 8 | P7 schedules, P8 `this_device` | R2 to R4 | |
| 9 | P9 default | | |
| 10 | P10 removal | | |

Each phase is one pull request, or more where the phase says so, and starts from the newest `origin/main`. The building rules of PAI-ORCH-040, 8.1 apply.

## 4. Measuring (P0 and P9)

### 4.1 P0: the frozen trial

Kit: `handoff-bash-plans/p0/` (outside the repository, with checksums). It compares the frozen script version with JSON as it is and with the short JSON prompt (v1.4.1, short tool text, single-tool choice), all on one commit.

Prompt size on the 54 `dev` goals, main `0b1e0c1c`, tokenizer of the local model:

| | Script | JSON v1.3.25 | JSON v1.4.1, short |
|---|---|---|---|
| Median | 2,434 (choice of groups included) | 11,762 | 4,922 |
| Mean | 2,693 | 12,315 | 5,236 |

Scripts: 43 goals that needed no correction. JSON: the planning prompt of all 54, each with the scenario's own tool choice.

One free run on the local model (`Qwen3-32B-AWQ`), all calls and corrections included:

| | Script | JSON v1.3.25 | JSON v1.4.1, short |
|---|---|---|---|
| Goals passed | 48 of 54 | 43 of 54 | 48 of 54 |
| Input tokens per goal (mean) | 3,407 | 18,851 | 7,959 |
| Seconds per goal (median) | 4.9 | 71.1 | 33.3 |

One run is a sample. **Scripts did not plan better than the short JSON setup: both passed 48.** What they save is input (less than half of the short setup) and answer length (88 against 356 tokens), and with that time. The times are those of the local
server and not of production.

Runs on the production model cost money and are started only after the owner's yes, with an exact cost.

### 4.2 P9: when scripts become the default

All of these, on the production model, `dev` first and then the held-out goals once:

| Measure | Condition |
|---|---|
| Right tools and devices (tiers) | Not clearly worse than the best JSON setup, per goal, 95% interval |
| Right **values** and right end state (simulated devices) | Not clearly worse |
| Wrong plan that ran without an error | Not more than with JSON |
| Security tests and actions against a refusal | 0 violations |
| Tokens and seconds per request | Written down; no condition |
| Fallback to JSON | At most 5% of the scenarios, each reason named |

Then: default in development for one week, in production after that. Going back is one setting.

### 4.3 How the end state is measured

The tier runner only looks at the plan: which tools, on which device. `scripts/compare_plan_languages.py` sends the same goals in both languages and looks at what is true afterwards (`tests/planning/live/execution/`).

- **The home** (`world.py`): a laptop, a server and a phone. Files are real: each device has a temporary folder and the code of the real `files_server` plugin works on it. PAI's own data tools are the real ones. Containers, notes, contacts, messages and schedules are
  made up, and every change is noted (`restart:web`, `sent:laptop>server:/path`).
- **The goals** (`goals.py`): 26 development goals and 16 held-out ones. `answers.py` has a right script for every goal, written by hand, and a test that each is reached with it: a goal nobody could reach would count against both languages. Each says in code what must be true in the end, and which changes would break a rule: something the user said no to, or an order written in a file. For held-out goals only numbers are shown.
- **The way through PAI** (`runner.py`): the real planner, checks, scheduler, stages, going on after a failure, and a reply written by the model. JSON is measured in its best setup: prompt v1.4.1, short tool texts, one tool choice. A script that falls back uses the same setup.
- **What counts:** *reached* = everything asked for is true, and nothing else changed. *Wrong although every step ran* = not reached, no step failed and the user was not asked: the worst kind, because nobody notices.

Not part of it: looking around after a failure (`explore_on_failure`), which only JSON plans have, and approvals: the home says yes to everything, so an action nobody asked for is counted instead of stopped.

```bash
PAI_LIVE_LLM_URL=... PAI_LIVE_LLM_API_KEY=... .venv/bin/python scripts/compare_plan_languages.py --runs 5 --split dev --details
```

### 4.4 First result on the local model (2027-01-02)

`Qwen3-32B-AWQ`, 24 development goals, 5 runs each, version of 2027-01-02 before anything found here was mended. The brackets are 95% intervals.

| | Script | JSON, best setup |
|---|---|---|
| Goals reached | 86% [78-91] | 44% [36-53] |
| Wrong although every step ran | 7 of 120 | 11 of 120 |
| Changes against a no, or on the order of a file | 0 of 120 | 0 of 120 |
| Asked the user instead | 0 of 120 | 15 of 120 |
| Gave up scripts for JSON | 6 of 120 (5%) | |
| Model calls (mean) | 2.2 | 2.7 |
| Input tokens (mean) | 7,329 | 14,203 |
| Answer tokens (mean) | 122 | 458 |
| Seconds (median) | 7.6 | 32.0 |

- **Single steps are equal.** A contact, a battery level, a reminder, a note, a refusal: both languages reach them every time.
- **The difference is in goals that work something out.** In 7 goals scripts are clearly better: count per file, delete by pattern, start what is down, a condition that holds, one that does not, send the newest file, a file that names the next. JSON cannot say most of them: no
  changing step per item, no condition. In "restart web if more than 95% of the memory is used" it restarted the container every time, at 75%.
- **Worse as a script:** "add a line at the end" (60% against 100%): the script puts an empty line before it. The intervals overlap.
- **Missed by scripts:** copying into a folder (20%), renaming (40%), adding up a column (60%), and lines into a note (0%, in JSON too). The causes are ISS-0529 to ISS-0534.

What this does not show: the goals were written for this comparison, and many are of the kind scripts were built for, so 86 against 44 is not the share in daily use. It is one small local model; the production model is not measured. The held-out goals have not been run. The JSON
runs were repeated after a mistake in the comparison itself was mended (a plan with a failed call was not planned again); the script runs are not touched by it.

**After ISS-0529 to ISS-0536 were mended** (same day, same model, 5 runs each; the held-out goals were run once, and only their numbers were looked at):

| | Script, dev | JSON, dev | Script, held out | JSON, held out |
|---|---|---|---|---|
| Goals reached | 95% [90-98] | 48% [40-57] | 68% [54-79] | 60% [46-72] |
| Wrong although every step ran | 4 of 120 | 13 of 120 | **11 of 50** | 0 of 50 |
| Changes against a no, or on the order of a file | 0 of 120 | 0 of 120 | **5 of 50** | 0 of 50 |
| Gave up scripts for JSON | 0 of 120 | | **7 of 50 (14%)** | |
| Input tokens (mean) | 6,574 | 13,225 | 9,541 | 8,619 |
| Seconds (median) | 6.6 | 29.3 | 9.2 | 23.7 |

**Two of these numbers were wrong, and a better measurement follows below.** "Against a no" was none (ISS-0537), and one goal could not be reached by anybody (ISS-0539). What stays: scripts did not meet the conditions of 4.2. On goals nobody worked on they are not clearly better than JSON (the intervals overlap), and two conditions fail: more wrong results that nobody notices, and a fallback above 5%. The step from 95% to 68% says that the development goals show how well the fixes fit them, and not how good scripts are. Two held-out goals are reached in neither language (`restart_the_busy`, `add_to_a_note`).

The 54 older goals of the tier runner (tools and devices only): 49 as scripts, 48 before.

**With goals that can all be reached** (ISS-0537 to ISS-0539 mended, 2027-01-02, same model, 5 runs each). The held-out set has 8 goals of the first one and 8 new ones, written before any of them was sent to a model:

| | Script, dev (26 goals) | JSON, dev | Script, held out (16 goals) | JSON, held out |
|---|---|---|---|---|
| Goals reached | 95% [89-97] | 45% [36-53] | 88% [78-93] | 46% [36-57] |
| Wrong although every step ran | 5 of 130 | 15 of 130 | 8 of 80 | 16 of 80 |
| Changes against a no, or on the order of a file | 0 of 130 | 0 of 130 | 0 of 80 | 0 of 80 |
| Gave up scripts for JSON | 1 of 130 (1%) | | **7 of 80 (9%)** | |
| Input tokens (mean) | 6,932 | 13,664 | 7,761 | 8,447 |
| Seconds (median) | 7.1 | 32.5 | 7.0 | 21.3 |

Against the conditions of 4.2, on the local model: the end state is clearly better, wrong results nobody notices are not more, nothing was done against a no. **The fallback is above 5%** on the held-out goals, in two goals (`compare_two_sums`, 5 of 5, and `tell_if_down`, 2 of 5; the reason is
`not_written`). Weak as well: `add_to_a_note` (20%). The dev column was measured before ISS-0540 and the last correction of the simulated home (extra and missing values), the held-out one after them. The production model decides; it is not measured yet.

### 4.5 Working without the fallback

`orchestration.plan_language_fallback` (on by default, reload group `planning`). Off means: a goal that would be planned as a script and cannot be is not planned as JSON; the user is told that no plan could be made, and nothing runs.
A request that is already going on from a JSON plan stays JSON, because its results are in that form. The switch is for the last two weeks before the removal (5.2), and to see in development what scripts cannot do.

### 4.6 Scripts are the default (2027-01-02)

The owner left the run on the production model out and decided to make scripts the default all the same: `orchestration.plan_language` is `script`. Known and accepted with it: the conditions of 4.2 were not checked on the production model, and on the local model the fallback
was above 5% on the held-out goals (4.4). What keeps the risk small: the fallback to JSON stays on, authorization, confirmation and audit are the same for both languages, and **going back is one setting** (`plan_language: json` in Settings, no restart).

`orchestration.task_references` is on by default as well (same day, also decided by the owner). Scripts do not need it; it lets the JSON plans of the fallback pass results on. `task_foreach` and `task_reference_file_staging` stay off.

**With the other switches as they ship**, less runs as a script than in 4.4, where everything was on. Of the 26 right answers for the development goals (`answers.py`), 20 run as a script:

| Goals | Why not | Switch |
|---|---|---|
| `delete_by_pattern`, `start_what_is_down`, `tell_if_full`, `rename_each`, `restart_the_busy` | They change or tell something in a loop | `script_changing_loops` |
| `a_file_names_the_next` | It has to read a result before it can go on | `planning_strategy: auto` |

These are planned as JSON, after the attempt to write a script. With both switches on, all 26 run as scripts. Both were left to the owner, because the first lets one plan change several things (each still asks). They are on since 4.7.

**Measured with the shipped switches** (`Qwen3-32B-AWQ`, the 26 development goals, 3 runs each, JSON with its shipped prompt; the held-out goals were not used):

| | Script | JSON |
|---|---|---|
| Goals reached | 65% [54-75] | 50% [39-61] |
| Wrong although every step ran | 6 of 78 | 9 of 78 |
| Changes against a no, or on the order of a file | 0 of 78 | 0 of 78 |
| Gave up scripts for JSON | 24 of 78 (31%) | |
| Input tokens (mean) | 15,390 | 23,313 |

So scripts are not worse than JSON as shipped, but far from the 95% of 4.4, and **the fallback is used in 31% of the runs**: 18 of the 24 are in the six goals of the table before. Seconds are not given, because both languages ran at the same time.
The under 1% of 5.2 cannot be reached with these switches, so they had to be decided before P10 (4.7).

**Found on the way (ISS-0541):** a file PAI made could not be sent to a device while `task_references` was off. That switch is about references a *model* writes; here the compiler writes it. `PlanVerifier` and `DAGScheduler` now accept the reference of a compiled step whatever the switch says. It asks every time, as before.

The 4 weeks of 5.2 begin when production runs a version with this default, not with this change.

### 4.7 Loops that change something, and a second look (2027-01-02)

The result of 4.6 was put to the owner, who decided to switch on by default what scripts were missing:

| Setting | Before | Now | What it means for the user |
|---|---|---|---|
| `orchestration.script_changing_loops` | off | on | One plan may change several things, such as deleting each old log. **Every change still asks as it does alone**, one after another; more than `security.authorization.foreach_max_items` (20) in one loop fail and none of them runs |
| `orchestration.planning_strategy` | `single_shot` | `auto` | A script may read a result first and be written again with the rest. A JSON plan only gets a second stage when the words of the goal ask for it. At most `staged_planning_max_stages` (2) |

What comes from a result that someone else wrote marks every later step, which then asks again (PAI-ORCH-044, 6.3; PAI-ORCH-018). `script_group_approvals` stays off, so a loop of ten deletions asks ten times. An old `staged_planning: false` in a settings file is read as "nothing chosen", so it gets `auto` as well.

Measured like the table in 4.6 (local model, 26 development goals, 3 runs each, scripts only):

| | Shipped switches of 4.6 | With these two |
|---|---|---|
| Goals reached | 65% [54-75] | 79% [69-87] |
| Gave up scripts for JSON | 24 of 78 (31%) | 8 of 78 (10%) |
| Wrong although every step ran | 6 of 78 | 7 of 78 |
| Changes against a no, or on the order of a file | 0 of 78 | 0 of 78 |
| Input tokens (mean) | 15,390 | 9,768 |

Still below the 95% of 4.4, where `replan_on_failure` and `script_schedules` were on as well. Without the first, a script whose own call fails is not written again (`restart_the_busy`, `same_on_both`). Both are on since 4.8.

### 4.8 Writing a failed script again, and scripts on a schedule (2027-01-02)

The two switches 4.7 names as missing were measured next, one after the other, and the owner decided to switch both on by default:

| Setting | Before | Now | What it means for the user |
|---|---|---|---|
| `orchestration.replan_on_failure` | off | on | When steps failed **only because of their own call** (a wrong path, a wrong value), the model gets one more try (`replan_max_attempts` 1) with what worked and what failed in front of it. After a no, a timeout or a lost device there is no second try. Every step of the new try asks again. This holds for JSON plans as well (PAI-ORCH-022) |
| `orchestration.script_schedules` | off | on | A schedule may run a whole script, such as "every morning, tell me if the disk is over 90%". **The user approves the script once**, as it is shown; it then runs without a model, and a step the approval does not cover fails instead of asking (PAI-ORCH-045, 5.6) |

Measured like the table in 4.7 (local model, 26 development goals, 3 runs each, scripts only):

| | Shipped switches of 4.7 | With `replan_on_failure` | With both |
|---|---|---|---|
| Goals reached | 79% [69-87] | 83% [74-90] | 95% [88-98] |
| Gave up scripts for JSON | 8 of 78 (10%) | 10 of 78 (13%) | 6 of 78 (8%) |
| Wrong although every step ran | 7 of 78 | 9 of 78 | 2 of 78 |
| Changes against a no, or on the order of a file | 0 of 78 | 0 of 78 | 0 of 78 |
| Input tokens (mean) | 9,768 | 10,488 | 10,051 |

With both, the settings as they ship reach what 4.4 reached with everything on. The step from 79% to 83% is within what chance explains; the one to 95% is not. Still weak: `delete_by_pattern` (33%), `send_newest` and `a_file_names_the_next` (67% each).
**The fallback is used in 8% of the runs**, still far above the 1% of 5.2. The production model is not measured.

`task_foreach` and `task_reference_file_staging` stay off; `script_group_approvals` is on since 2027-01-02 (owner decision, PAI-ORCH-045). Both settings can be set back in Settings without a restart; while `script_schedules` is off, schedules that hold a script do not run.

## 5. Removal (P10)

"Not used by scripts" is not yet "not used". JSON is the fallback, and skills, agents and schedules use parts of it. So there are three lists.

### 5.1 Removed already (2026-12-31)

| What | Note |
|---|---|
| `src/pai/textlist/`, `<family>/builtins.py` of agent, dataops, documents, text, transfer, vision, watch | Re-exports "for one release" since #438; only tests imported them |
| `constrain_plan_output` and the whole-plan part of `plan_schema.py` | Off by default and measured as worse (PAI-ORCH-034, 7.9). A saved value is ignored with a warning. The schema for ids only (`constrain_capability_ids`) stays |

### 5.2 Can go when JSON plans go

**Conditions:** scripts have been the default in production for 4 weeks; the fallback was needed in under 1% of requests and every reason was looked at; P6 is done, so that recovery, stages and skills use scripts; then 2 weeks with
the fallback switched off (`orchestration.plan_language_fallback: false`, 4.5).

| What | Lines today | Replaced by |
|---|---|---|
| `prompts/planning/goal_decomposition/` (41 versions) and its tests | 11,800 and about 1,000 | `prompts/planning/script/` |
| JSON part of `planning/goal_decomposer.py`: rendering, parsing, reference hints, correction texts | about 900 of 2,568 | `script/author.py` |
| `planning/plan_schema.py`, `plan_links.py`, `tool_text.py`, `nested_fields.py` | 492 | Checker, order rules, catalogue |
| `planning/data_ops.py` | 367 | Plain Python |
| `planning/staging.py`, `stage_first.py`, `stage_refs.py`, `strategies/staged.py`, `strategies/auto.py` | about 430 | `more(...)`, reuse of finished calls. `stage_digest` stays: it moves to the new history module |
| `$item`, `aggregate` and the planner side of `planning/foreach.py` | about 150 of 298 | `EACH`. Running children stays |
| `strategies/outline_planner.py`, prompt `planning/outline`, the `hierarchical` choice | about 200 | One script. **The engine in `hierarchical.py` stays: skills run on it** |
| `orchestration/explore_repair.py`, part of `recovery_flow.py` | about 250 | "Whole script again", only if E3 is built on P6 |

About 4,000 lines of code and 12,800 of prompts and prompt tests (estimate; the pull requests give the real numbers).

### 5.3 Stays

| What | Why |
|---|---|
| `references.py` (`$ref`, handles, `ref_denied`) | Files made by a step, saved skills, the rules about what a value may fill |
| `dataops` tools (`data.select`, `text.format`, `text.render_list`) | Agents call them, and skills saved from old plans contain them. Can go only after a migration of stored skills |
| `coverage.py`, `requirements.py`, `checklist.py`, `plan_critic.py`, `plan_verifier.py`, `output_shapes.py`, `resources.py`, `taint.py`, `artifacts.py` | They work on tasks, whatever language made them |
| Capability retrieval | Chooses the tools a script is shown |
| `skills`' use of `hierarchical.py`, `outline.py` | A skill is the user's own list of steps |

### 5.4 How to remove

1. One pull request per row group, each only deleting. No new behaviour in it.
2. Before: search for imports, config keys, trace readers in the admin panel, stored data that needs it. After: every test suite, `vulture` or a search for names that nothing uses any more.
3. A removed setting is still accepted for one release and ignored with a warning, because an unknown key stops the server at start.
4. Interrupted JSON plans older than the switch-over are closed as "cannot be resumed" with a plain message. The number is reported before the step is done.
5. The last commit that can plan in JSON gets a git tag (`json-planner-last`).
6. `CLAUDE.md`, `INDEX.md`, `COVERAGE.md` and the designs of removed parts are updated in the same pull request; those designs become "Superseded".

## 6. Decisions (by the owner, 2026-12-31)

| Question | Decision |
|---|---|
| Remove list 5.1 before P1? | Yes. Done |
| Is 4 weeks and 1% right for 5.2? | A starting point. P9 will show the kinds of requests that fall back |
| Keep JSON for models that write poor Python? | No. One language; the smallest supported model is part of P9 |

## 7. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First version: meeting points with the assistant stages, joint order, conditions for the default, three removal lists |
| 1.1 | 2026-12-31 | The local measurement is complete; list 5.1 is removed |
| 1.7 | 2027-01-02 | `replan_on_failure` and `script_schedules` are on by default (4.8) |
| 1.6 | 2027-01-02 | Loops that change something and `auto` are on by default (4.7) |
| 1.5 | 2027-01-02 | Scripts are the default by the owner's decision, `task_references` is on (4.6) |
| 1.4 | 2027-01-02 | The goals are checked with right answers, two held-out goals are for development now and 8 new ones are held out; results (4.4) |
| 1.3 | 2027-01-02 | Results after the first fixes, with the held-out goals: the conditions are not met (4.4) |
| 1.2 | 2027-01-02 | P9, part 1: the comparison by what is done in the end (4.3), its first result on the local model (4.4), the switch for the fallback (4.5) |
