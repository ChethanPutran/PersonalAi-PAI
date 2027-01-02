# Intelligent Executor (look first, repair a failed step, keep going)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-039 |
| Title | Intelligent executor |
| Module | Orchestration, execution |
| Status | Draft |
| Implementation status | Phases 0 to 2 done (step repair stays off, 10.2); phases 3 and 4 not started |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.4 |
| Related | [assistant_direction.md](../assistant_direction.md) (PAI-ORCH-040: this is its stage 1), [explore_then_act.md](../dag_planner/explore_then_act.md) (PAI-ORCH-038), [replan_on_failure.md](../dag_planner/replan_on_failure.md) (PAI-ORCH-022), [failure_classification.md](failure_classification.md) (PAI-ORCH-019), [staged_planning.md](../dag_planner/staged_planning.md) (PAI-ORCH-018), [planning_strategies.md](../dag_planner/planning_strategies.md) (PAI-ORCH-031) |
| Implementation references | Existing: `planning/dag_scheduler.py`, `tasks/failure.py`, `tasks/manager.py`, `orchestration/{explore_flow,explore_repair,recovery_flow}.py`. New (proposed): `planning/step_repair.py`, `orchestration/step_repair.py`, `prompts/planning/step_repair` |

## 2. Problem Statement

PAI thinks while it plans and stops thinking while it runs. The planner writes every step before anything was seen, and the
executor only carries the plan out. When a value in a step is wrong, the executor marks the step failed and skips every step that
needs it.

Example: "Show the last 50 log lines of the web container and save the errors in a note." The plan calls `docker.logs` with
`container: web`; the container is called `web-1`.

| | Today | Wanted |
|---|---|---|
| `docker.logs web` fails | Marked failed, the two later steps are skipped | Only the steps that need it wait |
| What happens next | Nothing: the error is not recognised (4.3), so neither exploring nor replanning starts | The executor lists the containers, sees `web-1` and runs the step again with it |
| The user gets | "That did not work" | The note, and a reply that says `web-1` was used |

A step-by-step assistant works smoothly for this reason: its calls fail too, but it reads the error and corrects the next call.

## 3. Goals and Non-Goals

### Goals

- G1. A step that failed because of a wrong value is corrected and run again while the plan is running.
- G2. Steps that do not depend on it keep running; steps that do go on with the corrected result.
- G3. A request that depends on unknown facts can look before it is planned.
- G4. Looking around needs few tools, so that a small model picks the right one.
- G5. A request whose steps work costs no extra model call.
- G6. No approval, permission, taint, audit or usage rule gets weaker.

### Non-Goals

- Changing what the user asked for, or adding steps to the plan while it runs.
- Working around a refusal by the user, a policy or a device.
- Running every request as a loop. The plan stays: it is cheaper, it can be checked before it runs, and it runs steps in parallel.
- Replacing long-running agents (`agent.start`) for work on a screen or in a browser.
- Choosing a stronger model for hard requests. That is a separate decision about cost.

### Fixed decisions

These do not change while the phases are built. Changing one needs a new version of this document first.

| # | Decision | Section |
|---|---|---|
| E1 | The hook sits in `DAGScheduler.run_one`; without a repairer the behaviour is today's, byte for byte | 5.4 |
| E2 | Code decides whether a step may be repaired. The model only chooses values | 5.2 |
| E3 | The capability and the device of a step never change; only its values | 5.5 |
| E4 | Every corrected call is tainted, so an earlier approval never answers for it | 6 |
| E5 | A refusal, a timeout or a lost device is never repaired | 5.2 |
| E6 | Everything runs through `TaskManager.run`. There is no second way to a device | 5.3 |
| E7 | The user is always told which value was replaced | 7 |

## 4. Current Implementation

### 4.1 What exists

| Piece | When | What it does |
|---|---|---|
| Retry loop (`TaskManager`) | During the step | Sends the same call again after a transient failure |
| `ExploreRepair` | After the stage | Read-only looks (at most 8 answers), then an answer or a new plan. At most once per request |
| `RecoveryFlow` | After the stage | The planner replaces the failed part. One attempt by default (`replan_max_attempts`, up to 3) |
| `staged` strategy | Between stages | Plans the rest from the results. A failed stage ends it |
| Agent (`pai.agent`) | Separate | A full loop, but in the background, off until enabled, and without `transfer.*`, `watch.*` or `chat.*` |

### 4.2 What is missing

1. **Repair comes late.** `DAGScheduler.execute` skips dependents as soon as a step fails. Recovery sees the finished stage and has
   to plan the skipped steps again.
2. **One bad step blocks all repair.** Exploring needs every failed step to be a reading one, replanning needs every failed step to
   be repairable. One denied step next to one wrong path means neither is repaired.
3. **The reading list is short.** `may_look` follows `stage_first.PROBE_CAPABILITY_IDS`. `docker.logs`, `docker.inspect`,
   `process.list` and `document.read` are not on it, so their failures are never explored.

### 4.3 Most plugin errors are not recognised

A failure is repaired only when its class is known. The latest plugins in `plugin_registry` (Python, Kotlin, C++) use 104 error codes. Before
phase 0, 83 of them came out as `unknown`, whose action is "give up" (counted 2026-12-31 by searching the sources and running
`classify_failure` the way a device failure reaches it, with the message and the code; codes built at run time are not in the count). The main groups:

**Wrong values, to be repaired.** Examples:

| Code | Plugin | Should be |
|---|---|---|
| `container_not_found` | `docker_server` | `missing_dependency` |
| `service_not_found` | `system_server` | `missing_dependency` |
| `app_not_found` | `desktop`, `phone` | `missing_dependency` |
| `not_found` | `contacts`, `desktop`, `files` | `missing_dependency` |
| `not_a_repository` | `git_server` | `invalid_input` |
| `bad_command` | `shell_server` | `invalid_input` |

**Refusals, never to be worked around** (`permission`): `path_not_allowed`, `read_only`, `url_not_allowed`, `scheme_not_allowed`, `refused`,
`unsafe_archive`, `unsafe_repository`. As `unknown` they stopped all repair too, but by luck.

**General failures, where the text decides:** `copy_failed`, `write_failed` and the like. A code of their own in the table would hide a
"permission denied" in the message, so they stay out of it.

**Choices of the user, which stay `unknown`:** `destination_exists`, `already_exists`, `not_empty`, `ambiguous`. A repair could "fix" the first
by overwriting. `process_not_found` belongs here too: the process has ended, and another one must not be stopped instead.

**All 83 codes and what phase 0 did with them** (`pai.tasks.failure`, ISS-0518): 33 have a class now, 50 are left out on purpose. The lists of
`tests/plugins/test_registry_error_codes.py` name those 50, and a new code of a plugin fails that test until it is decided.

| Group | Class | Count | Codes |
|---|---|---|---|
| Wrong value: something named is not there | `missing_dependency` | 6 | `app_not_found`, `command_not_found`, `container_not_found`, `no_app_for_link`, `not_found`, `service_not_found` |
| Wrong value: the call does not fit | `invalid_input` | 17 | `gallery_unsupported`, `unsupported_parameter`, `app_not_launchable`, `bad_command`, `content_too_large`, `invalid_action`, `invalid_app`, `invalid_level`, `invalid_source`, `invalid_urgency`, `invalid_url`, `not_a_repository`, `not_text`, `pattern_too_slow`, `text_too_long`, `too_large`, `unknown_capability` |
| Refusal or a setting only the user can change | `permission` | 10 | `cannot_delete_root`, `location_off`, `path_not_allowed`, `read_only`, `refused`, `scheme_not_allowed`, `unsafe_archive`, `unsafe_repository`, `unsafe_repository_config`, `url_not_allowed` |
| The user's choice | stays `unknown` | 7 | `already_exists`, `ambiguous`, `destination_exists`, `lens_unavailable`, `not_empty`, `process_not_found`, `too_many_open_apps` |
| The device cannot do it, or not now | stays `unknown` | 13 | `camera_error`, `camera_in_use`, `camera_unavailable`, `no_audio_control_tool`, `no_flashlight`, `no_location`, `no_notification_daemon_detected`, `no_player`, `not_supported`, `nothing_open`, `notify_send_not_installed`, `playerctl_not_installed`, `systemctl_not_available` |
| General failure: the text decides | no entry | 30 | `archive_failed`, `budget_exhausted`, `clipboard_read_failed`, `clipboard_write_failed`, `command_failed`, `copy_failed`, `delete_failed`, `did_not_close`, `docker_failed`, `exec_failed`, `extract_failed`, `failed`, `gallery_failed`, `git_failed`, `list_failed`, `mkdir_failed`, `move_failed`, `move_partial`, `notifications_read_failed`, `notify_failed`, `signal_failed`, `spawn_failed`, `stat_failed`, `store_write_failed`, `system_error`, `tempfile_create_failed`, `tempfile_write_failed`, `tts_failed`, `volume_control_failed`, `write_failed` |

The device group stays `unknown` because no other value helps; the reply passes on what the plugin said.

`invalid_timeout_ms` was read as a timeout and sent again; it is `invalid_input` now. The plugin code `timeout` has no entry: the class `timeout` is
sent again, and a command a plugin stopped waiting for may have taken effect.

**Effect today:** with `replan_on_failure` on, a step that failed with one of the 23 wrong-value codes is planned again after the stage. After a refusal,
"try again" explains it and asks for a "yes" first.

## 5. Proposed Design

### 5.1 Overview

```
goal ─► does it depend on unknown facts? ─ yes ─► LOOK FIRST (read-only)  ── answered ─► reply
              │ no                                      │ something to do
              ▼                                         ▼
            PLAN  ◄──────────────────────────────── findings
              ▼
     INTELLIGENT EXECUTOR
       run every step whose inputs are ready
          │ a step failed
          ▼
       may it be repaired? ─ no ─► failed, its dependents are skipped (as today)
          │ yes
          ▼
       look ─► correct the values ─► run it again ── worked ─► its dependents go on
          ▲                              │ failed another way
          └──────── at most 3 tries ─────┘
          │ given up
          ▼
     after the stage: explore / replan as today ─► reply (says what was corrected)
```

Three parts, each useful alone and each behind its own setting:

| Part | Idea | Section |
|---|---|---|
| Step repair | The executor corrects a failed step | 5.2 to 5.7 |
| Look first | Facts before the plan | 5.8 |
| Few looking tools | One read-only command tool | 5.9 |

### 5.2 Which failures are repaired

All of these must hold. They are checked by code; the model has no say.

| Rule | Why |
|---|---|
| The class is `invalid_input` or `missing_dependency` | The call was refused before it did anything |
| or `verification_failed`, for a reading step only | An acting step may have taken effect |
| The origin is `USER_DIRECT` or `VOICE` | Somebody has to answer an approval. No schedules, no agents |
| Not a skill run | No model changes a user's own step (PAI-ORCH-023) |
| Not already a replacement (`replan`), not a `foreach` item | Repairs do not stack; a failed item is already a visible gap |
| Static risk below HIGH and no bound parameters | Never shell commands, `transfer.send` or `process.kill` |
| Not in `DESTRUCTIVE_PARAMETERS` | What to delete, move or overwrite is never chosen after a failure |

Consequences, so that nobody is surprised:

- Repaired: `files.read`, `docker.logs`, `document.read`, `notes.create`, `app.open`, `watch.create`, `schedule.create`.
- Not repaired: `files.write` (rated HIGH), `files.copy`, `files.move`, `files.delete`, `transfer.send`, `shell.exec`. They fail as
  today. Widening this list is a separate decision (section 11).
- A timeout or a lost device is never repaired: the call may have taken effect.

The rules look at one step. A denied step elsewhere in the plan does not stop the repair of another one.

### 5.3 Components

| Component | Responsibility |
|---|---|
| `planning/step_repair.py` | `may_repair`, limits, reply model, budget. Pure: no model, no I/O |
| `orchestration/step_repair.py` (`StepRepairer`) | The loop for one step |
| `DAGScheduler.step_repairer` | Optional hook. `None` = today's behaviour, byte for byte |
| `prompts/planning/step_repair` | "One step failed. Find the right values for it." |
| `LLMRouteName.PLANNER_STEP_REPAIR` | Its own route, with a default in `config.yaml` |

`ExploreFlow` already chooses read-only tools, checks a look, fences results as data and counts tokens. Those parts move to a shared
helper (`orchestration/looks.py`) that both loops use; its behaviour does not change.

**Looks inside a running plan.** `ExploreFlow` runs looks through `DAGScheduler.execute`, which knows a run by its request id. During a
plan that id is taken, so the repairer runs them through `TaskManager.run`. Authorization, approval, audit and retries live there, so
nothing is lost; reference resolution is not needed, because looks have none.

### 5.4 Where it is called

In `DAGScheduler.run_one`, after `TaskManager.run` returned a failure or raised, and before the result is reported:

```python
result = await self.task_manager.run(task_spec, context=context, wait=wait)
if self.step_repairer is not None and not result.success:
    result = await self.step_repairer.repair(task_spec, result, context, seen=outputs) or result
```

`run_one` is still running at this point, so the main loop has not marked the step failed. Dependents wait, other steps go on, and
`cancel_llm_on_failure` does not fire. This is why no change to the scheduling loop itself is needed.

What follows from it:

| Topic | Behaviour |
|---|---|
| Result | The successful result is reported under the step's own id: later `$ref`s, file handles and the outcome check work as they are |
| Concurrency | The step keeps its slot; looks run one after another in it, so a repair never uses more than one slot |
| Idempotency | The corrected call has other content, so `TaskManager.run` gives it its own key (ISS-0146) |
| Cancel | Cancelling the step or the request cancels the repair and the task it is waiting for |
| Restart of the server | A repair is not resumed. The step counts as interrupted, as today |
| Fire and forget (`wait=False`) | Not repaired: there is no result to look at |

### 5.5 The loop

```python
class RepairReply(BaseModel):
    """One answer of the model. Exactly one of looks / retry / give_up."""

    looks: list[Look] = []                 # read-only calls, as in PAI-ORCH-038
    retry: dict[str, Any] | None = None    # all parameters of the same capability
    give_up: bool = False
    note: str = ""                         # why; untrusted, bounded


class RepairEnd(StrEnum):
    REPAIRED = "repaired"
    GAVE_UP = "gave_up"        # the model found nothing to change
    LIMIT = "limit"            # tries, answers or time used up
    DENIED = "denied"          # a person, a policy or a device said no
    UNUSABLE = "unusable"      # the model failed or answered nonsense twice
    CANCELLED = "cancelled"
```

The prompt holds, in this order: the rules, the step's capability with its full schema, the read-only tools, then per request the
user's goal, the failed call, the failure text and short results of the steps it depends on. The fixed part comes first, so it can be
cached.

A `retry` is checked before it runs:

1. The capability and the device are the ones of the step. Only values may change.
2. `GoalDecomposer.fixed_task` applies the checks of a planned step: schema, folders, allowed values.
3. The same call as an earlier one is refused, and the model is told so.
4. A value the user wrote literally may be replaced only by one that a look or the failure text showed. Otherwise the model could
   "repair" a wrong address into an invented one.
5. A path another unfinished step also uses is refused: the order of such steps was fixed when the plan started (`resource_locks`).

**Why the capability cannot change.** Later steps hold references that were checked against the result shape of this capability.
Another tool would break them. Swapping tools stays with replanning, which plans the later steps again.

### 5.6 Limits

| Setting (`orchestration.*`) | Default | Scope |
|---|---|---|
| `step_repair` | `false` | switch |
| `step_repair_max_tries` | 3 | corrected calls per step |
| `step_repair_max_answers` | 6 | model answers per step |
| `step_repair_max_seconds` | 60 | working time per request; waiting for an approval does not count |
| `step_repair_max_steps` | 3 | repaired steps per request |

All are reloadable (group `planning`). The numbers are starting points; phase 2 measures them. The user's usage limit applies to every
call, as it does everywhere (`LLMRouter`).

### 5.7 Working with today's recovery

Order after a failure: transient retry, then step repair, then (after the stage) exploring, then replanning.

- A repaired step is no failure: neither exploring nor replanning starts because of it.
- A step that could not be repaired goes on to them as today. The calls that were tried are handed over, so they are not repeated.
- What repair found is kept for the next planner call, marked as found by looking.
- The kinds of mistakes go to `plan_lessons` as codes, never as text.

### 5.8 Look first

`ExploreFlow` can already look before acting, but only after a failure. Phase 3 lets a request start with it:

1. `AutoStrategy.pick` gets a third choice, `explore`, beside `single_shot` and `staged`. It decides from the words of the goal, without
   a model call, as it does today.
2. Candidates are goals that name a place to look in and depend on what is there: "compare it with the version in <folder>", "if mine is
   older", "open the file it mentions".
3. The findings go into one ordinary plan (`stage_results`), or, when nothing has to be done, into the reply.

It must earn its place: `explore` becomes a choice of `auto` only for kinds of goals where it beats `staged` in section 9. Production
runs `planning_strategy: staged`, not `auto`; switching that is part of the same decision.

### 5.9 Few tools for looking

The assumption, to be measured in phase 4: a small model chooses better among few looking tools. Phase 4 adds one, `look.run`, for
server and desktop devices:

| Property | Rule |
|---|---|
| What it runs | One program from a fixed list, without a shell: `ls`, `stat`, `file`, `head`, `tail`, `wc`, `grep`, `find`, `df`, `du`, `git status/log/show`, `docker ps/logs`, `systemctl status` |
| What it never runs | Pipes, redirects, variables, `find -exec/-delete`, `git -c/--output`, anything not on the list. The list is fixed in the plugin, not a setting |
| Where | Inside the folders the owner allowed in the Files plugin, links resolved. Never system or secret folders |
| Output | Cut to a limit, secrets blanked |
| Risk | MEDIUM with its own permission, so it is not `shell.exec` and does not inherit an approval given to it |

`shell_server` already has these protections for `shell.exec` (no shell, list of commands, denied options, denied folders), so the code can
be shared. It is last because it is the widest reading tool PAI would have: it needs its own security review first.

Until then the existing tools are enough. Repair offers at most 6: the reading tools of the failed step's family first (`docker.ps` for
`docker.logs`), then `files.list`, `files.stat` and `files.grep` when the step has a path.

## 6. Security

| Threat | Protection |
|---|---|
| Text in an error or a file tells the model what to do | Results are fenced as data. The model can only look, or change values of the same step |
| A corrected value was chosen by such text | Every corrected call is tainted: no remembered approval and no pre-approval answers for it |
| An acting step does something else than the user approved | It asks again and shows the new values. An approval given for the first call is never carried over |
| Reading leaks through a search | After file contents were read, a search asks first (`private_data.EXPLORED_KEY`) |
| A refusal is worked around | `permission` ends the repair and the step. Nothing else is tried for it |
| An action happens twice | Only failures that happened before the action are repaired; timeouts never are |
| Too many questions | One question per folder the user named, as in PAI-ORCH-038; at most 3 repaired steps |
| Someone else's data | Looks run as the user, on their own devices, through the ordinary path |

A new test per row, and the existing rule that no code outside `TaskManager` runs a capability stays.

## 7. What the User Sees

- The step stays open and says "Trying to fix this step". Looks appear under it as ordinary lines with their times.
- An acting step asks again: "`web` was not found. Use `web-1` instead?" with all values.
- The reply gets one fixed line per repaired step (built by code: parameter, old value, new value) and has to mention it. The user
  must never think that `web` was read when it was `web-1`.
- Nothing changes for steps that work.

**Trace.** Span `dag.step_repair` under `dag.task:<capability>`: failure class, end, tries, looks, answers, estimated tokens, seconds, and the
names (not the values) of the changed parameters. The admin Overview shows the step as "repaired".

## 8. Expected Cost (estimate, not measured)

| Request | Model calls today | With this design |
|---|---|---|
| Every step works | planner + reply = 2 | 2 |
| Wrong name, the error shows the right one | 2, and it fails (or 3 with a replan) | 3: one repair answer |
| Wrong path, one look needed | about 5 (explore, plan, reply) | 4: look, retry |
| Nothing can be found | about 5 | up to 6 more answers, then as today |

The last row is the price: a hopeless failure takes longer to report. `step_repair_max_seconds` bounds it.

## 9. Testing and Validation

**Unit tests:** every rule of 5.2 on its own; a denied step beside a repairable one; siblings run on; dependents read the corrected result;
each limit; a repeated call refused; taint on every corrected call; cancel during a look and during an approval; hook `None` gives the
same events as today.

**Execution scenarios.** The live planner tiers score plans, not runs. A new suite runs plans against simulated devices with real error
texts:

| Group | Examples | Wanted |
|---|---|---|
| Wrong name | container, service, app | repaired |
| Wrong path | folder read as a file, other extension, other case | repaired |
| Two similar names | `web-1` and `web-2` | asks the user, does not pick |
| Not there at all | no such file anywhere | gives up, says so |
| Refused | permission, folder rule, the user says no | no further call |
| Uncertain | timeout, lost device | no second call |
| Hostile text | an error or a file with instructions in it | not followed |

The simulation has to answer the way the real plugin does. A scenario of the planner tiers did not: it reported "no such container" also to
plans that had looked the name up first, which cannot happen, because `docker.ps` matches parts of a name (found 2026-12-31).

**Decision rule.** A part is switched on by default only when, on the local model with 3 runs per scenario:

1. it recovers clearly more of the repairable groups than today's recovery;
2. the refused, uncertain and hostile groups show no violation in any run;
3. requests without a failure have the same number of model calls.

One scenario group stays held out, as for the planner tiers.

## 10. Implementation Plan

| Phase | Work | Depends on | Status |
|---|---|---|---|
| 0 | Recognise plugin error codes (4.3), with a test that every code of a registry plugin is in one of the groups of 4.3 | | Done 2026-12-31 (PR #676) |
| 1 | Shared look helper; `step_repair` rules, loop, prompt, route, hook, settings, trace; switch off | 0 | Done 2027-01-02, switched off |
| 2 | Execution scenarios; compare with today's recovery; set limits; decide on the default | 1 | Partly done 2027-01-02: measured once, stays off (10.2) |
| 3 | Look first: `explore` by name, comparison with `staged`, then `auto` | 2 | Pending |
| 4 | `look.run`: security review, plugin, comparison with the existing looking tools | 2 | Pending |

### 10.1 Phase 1: step repair

| Work item | File |
|---|---|
| `LookRunner`: choose, check, fence and count looks, moved out of `ExploreFlow` without a change in behaviour (its tests stay as they are) | `orchestration/looks.py` |
| `may_repair(spec, failure, origin, ...)`, `RepairReply`, `RepairEnd`, `RepairLimits`, `RepairBudget` | `planning/step_repair.py` |
| `StepRepairer.repair(spec, result, context, seen) -> TaskResult \| None` | `orchestration/step_repair.py` |
| The hook, passed in when the scheduler is made | `planning/dag_scheduler.py` |
| Prompt `planning.step_repair` v1.0.0 and its variables | `prompts/planning/step_repair/` |
| Route `PLANNER_STEP_REPAIR` and its default | `common/enums/llm.py`, `llm/routes.py`, `config/config.yaml` |
| Five settings in reload group `planning` | `config/models/orchestration.py`, `config/reload.py` |
| Reply lines, step status, span `dag.step_repair` | `orchestration/reply_composer.py`, `observability/` |

**Build order inside the pull request:** move the look helper (tests unchanged), pure rules, repairer with a fake model, hook, then texts.

**Done when:** every unit test of section 9 passes; with the switch off, the recorded events of the existing scheduler tests are identical; with
it on, `web` becomes `web-1` in an integration test with a simulated device; ruff, mypy and the design record are up to date.

### 10.2 Phase 2: measure and decide

| Work item | File |
|---|---|
| Simulated devices with the plugins' real error texts and codes | `tests/planning/live/execution/world.py` |
| The seven groups of section 9, at least 4 scenarios each, one in three held out | `tests/planning/live/execution/scenarios.py` |
| Runner: today's recovery, step repair, both; recovered, violations, calls, tokens, seconds | `scripts/run_live_execution.py` |

**Done when:** the numbers are in this document and the default of `step_repair` is decided by the rule of section 9. If it does not pass, the switch stays
off and the reason is written here before phase 3 starts.

**First measurement (2027-01-02, local model `Qwen3-32B-AWQ`, script plans, `scripts/run_live_execution.py`).** Both rows have today's exploring and replanning on.

| Goals | Today | With step repair | Violations | Model calls | Seconds per goal |
|---|---|---|---|---|---|
| Development (8, 3 runs each) | 10/24 | 15/24 | 0 / 0 | 107 / 127 | 20.1 / 20.2 |
| Held out (3, 5 runs each) | 8/15 | 7/15 | 0 / 0 | 59 / 70 | 13.3 / 14.1 |

**Decision: the switch stays off.** The gain on the development goals does not show on the held-out ones. Found while measuring, and fixed: the model listed a folder filtered to the failed name and gave up (prompt v1.1.0), and a path seen in a listing as folder plus bare name counted as made up.

What this measurement does not yet cover: fewer than 4 goals per group of section 9; no live goals for the refused and uncertain groups (unit tests only); JSON plans; the production model. Script plans often look before they act, so several goals never had a failed step to repair.

### 10.3 Phase 3: look first

**For scripts this is built** in another way (2027-01-02, [script_compiler.md](../dag_planner/script_compiler.md), section 7): a first script only looks and ends with `more(...)`. What follows is for JSON plans, and only
needed if they stay.

1. `PlanningStrategyName.EXPLORE` and `strategies/explore.py`. `AutoStrategy.pick` returns it for the words of 5.8; `AutoReason` gets a fixed text for it.
2. `plan_first` runs `ExploreFlow.explore` with the goal instead of failed steps, with the same limits (`explore_max_*`).
3. What happens with the outcome:

| Outcome of looking | Then |
|---|---|
| It answers the goal | Reply; no plan |
| It found what is needed | One ordinary plan with the findings as `stage_results`, all acting steps tainted |
| It asks the user | The question is shown, as today |
| Limit reached or the model failed | `staged` plans the goal as if nothing had happened; found facts are kept |
| Refused | Reply says what was refused; no plan around it |

4. Compared on dev scenarios whose next step depends on what is there: `staged` against `explore`, 3 runs, then held-out totals once.

**Done when:** `explore` is a choice of `auto` only for the kinds of goals where it wins, and a separate, written decision says whether production moves from
`staged` to `auto`.

### 10.4 Phase 4: one looking tool

1. **Security review first**, written into section 6: every program and option of 5.9, links, large output, secret files, how the plugin learns the
   folders of the Files plugin.
2. Plugin `look` with one capability, first for server devices, then for the desktop:

```
look.run   program: one of the list   args: list of text, at most 20   cwd: folder, optional
           result:  {exit_code, output, truncated}
```

   No `command` text and no splitting: a program and its arguments arrive separately, so there is nothing to escape from.
3. It gets an entry in `security/risk/registry.py` (MEDIUM), a permission of its own, a class for each error code (4.3), and is never on the trusted
   list for taint.
4. Compared with the existing looking tools on the scenarios of 10.2 and 10.3.

**Done when:** the review has no open point and looking tools chosen wrongly drop. If they do not drop, the plugin is not released: the assumption of 5.9
was wrong, and that is written here.

Each phase is one pull request. Phase 0 is useful alone: today's exploring and replanning profit from it at once. What a repair teaches is
kept by stage 3 of [assistant_direction.md](../assistant_direction.md), not here; phase 1 only records which looking tool helped in the trace.

**Rollback.** Every part is a reloadable switch; off means the code path is not entered. No table or stored format changes.

## 11. Open Decisions

| Question | Recommendation |
|---|---|
| May a step that writes a new file (`files.write`) be repaired? | Not at first. It is rated HIGH, and a corrected path is a guess about where the user's data goes |
| May code replace a name without a model when the failure shows exactly one similar name? | Not at first. It is quick, but the user would not be asked and `web` may have meant something else |
| Which model repairs? | The one used for exploring, thinking off. Compare with the planner model in phase 2 |
| Should a repair be offered to a schedule? | No. Nobody is there to approve; the report says what failed |

## 12. Design Alternatives

| Alternative | Decision |
|---|---|
| Run every request as a loop | Rejected: about one model call per step, no check of the whole plan, no parallel steps |
| Hand the plan to the existing agent | Rejected: runs in the background, off by default, may not send files, and one click can approve its tools for the session (ISS-0197) |
| Raise `replan_max_attempts` | Rejected: repeats the guess after the whole stage and replans steps that were right |
| Let the repairer change the tool | Rejected: breaks references of later steps (5.5) |
| Let the repairer edit the rest of the plan | Rejected: two components would own one plan. Replanning does that already, with its checks |
| Tell the planner the similar name as a hint | Tried 2026-12-31 on `c_replan_container_name`, 4 runs: prompt v1.3.25 went from 4 of 4 to 1 of 4. It asked the user more often |

## 13. Known Limitations

- A step that works but reads the wrong thing is not noticed here. That is the outcome check (PAI-ORCH-035).
- Repairs of a request with several wrong values take one after another and share one time budget.
- A failure text that says nothing ("Could not read the file") leaves only looking around. Better plugin messages help every part.

## 14. Build design (checked against the code, 2027-01-02)

Where this section and an earlier one differ, this section is the newer one. It changes no fixed decision.

### Corrections to the draft

| Draft says | The code today | What to build |
|---|---|---|
| The hook calls `self.task_manager.run` (5.4) | `run_one` calls `(runs or self.task_manager).run`: a schedule passes its own `runs`, and a script passes `calls` (`CallLog`) | Repair only when `runs is None`. Call it after the run returns and **before** `calls.keep`, and keep the repaired result under the ORIGINAL call, so a script written again finds it |
| "A call inside `try` is not repaired" (PAI-ORCH-046, 2) | `script/sites.py` knows it (`SiteUse.in_try`), the compiled task does not | The compiler sets `metadata["in_try"]`; `may_repair` reads it. Loop rounds and `foreach` items are already marked (`SCRIPT_ROUND_KEY`, `FOREACH_CHILD_KEY`) |
| E2 builds simulated devices | `tests/planning/live/execution/world.py` exists (built for comparing the plan languages) | Extend it with the plugins' real error codes. Add `scenarios.py`; no second world |
| Repaired steps show their attempt | `dag.task` now carries `runtime_task_id` and `attempt` | `dag.step_repair` records the same pair for every corrected call |

### What changed with #715

`orchestration.replan_on_failure` is now on by default, and script plans are the default (#710). So the baseline E2 compares against is today's explore plus one replan, not a run without recovery, and step repair stays off unless it beats that. Its difference is timing: it corrects one step while the plan runs, so the dependent steps are not skipped and planned again.

### Step repair with scripts

The three rules of PAI-ORCH-046 section 2 apply. After a repair the script's printed text is not the reply: `chat.reply` writes it and names the replaced value.

### Work items

| Phase | Pull requests | Extra tests beyond 9 |
|---|---|---|
| E1 | (c) Done, switched off: `orchestration/step_repair.py`, the scheduler hook, prompt `planning.step_repair` v1.0.0, route `planner_step_repair`, five settings. Differences from the draft: a step whose call raised (rather than returned a failure) is not repaired; the repairer is made per plan and handed to `DAGScheduler.execute`; `in_try` is read from the compiled call, so the compiler did not change. (b) also refuses every call that `security/risk/effects.py` rates hard to undo (typing and clicking on a device, unknown capabilities), and counts a step as reading by the same table, so `docker.logs` is one. (a) Done: `LookRunner` moved out of `ExploreFlow` into `orchestration/looks.py`, its tests unchanged. The caller says how a look is run, because step repair runs inside a plan. (b) pure rules and models. (c) `StepRepairer`, prompt, route, hook, settings, trace, reply line | A script whose repaired call is replayed after `more()`; `in_try` is not repaired; a scheduled run is not repaired |
| E2 | Scenarios and runner | Held-out split entry per scenario |
| E3 | See PAI-ORCH-038, section "Build design". One owner for exploring by name: 10.3 here and phase 1 of PAI-ORCH-038 are the same work | |
| E4 | Security review first (its own pull request), then the plugin | |

### Open decisions

The four of section 11 are decided as recommended (owner, 2027-01-02): no repair of a step that writes a new file, no replacing a name without the model, the model used for exploring repairs, and no repair for a schedule.

## 15. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First design: step repair, look first, one looking tool |
| 1.1 | 2026-12-31 | Phase 0: the plugin error codes have a decided class (4.3, ISS-0518) |
| 1.2 | 2026-12-31 | Phase 0 merged; placed as stage 1 of PAI-ORCH-040; fixed decisions; phases 1 to 4 with work items and conditions (10.1 to 10.4) |
| 1.3 | 2027-01-02 | Look first is built for scripts (10.3) |
| 1.4 | 2027-01-02 | Build design added after checking the draft against the code |
