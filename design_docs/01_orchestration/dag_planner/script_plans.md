# Script Plans (the model writes Python, PAI compiles it to the task DAG)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-042 |
| Title | Script plans |
| Module | [01 Orchestration](../README.md) |
| Status | Draft |
| Implementation status | Not started. A trial checker exists outside the repository; it reads and checks scripts but builds no tasks |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2026-12-31 |
| Version | 1.0 |
| Replaces | [shell_script_planner_design.md](shell_script_planner_design.md) (PAI-ORCH-013, never built): same idea, with Python instead of a shell |
| Related | [planning_strategies.md](planning_strategies.md) (PAI-ORCH-031), [task_references_design.md](task_references_design.md) (PAI-ORCH-011), [foreach_fan_out.md](foreach_fan_out.md) (PAI-ORCH-006), [data_dependent_plans.md](data_dependent_plans.md) (PAI-ORCH-034), [resource_locking.md](resource_locking.md) (PAI-ORCH-026), [plan_tiers_live.md](plan_tiers_live.md) (PAI-ORCH-033), [scheduled_actions.md](../task_scheduler/scheduled_actions.md) (PAI-ORCH-010) |
| Related ADRs | [ADR-0006](../../99_architecture_decisions/ADR-0006-plan-scripts-run-in-own-interpreter.md) (proposed with this design), [ADR-0003](../../99_architecture_decisions/ADR-0003-fan-out-registered-aggregators-only.md), [ADR-0004](../../99_architecture_decisions/ADR-0004-fan-out-security-settings.md) |
| Implementation references | Existing: `planning/{models,dag_scheduler,foreach,references,taint,artifacts,resources}.py`, `planning/strategies/`, `planning/goal_decomposer.py` (`fixed_task`), `tasks/manager.py`. New (proposed): `planning/script/`, `planning/strategies/script.py`, `prompts/planning/script/` |

## 2. Problem Statement

The planner writes a plan as JSON in a language that exists only in PAI: `$ref`, JSON Pointers, `depends_on`, `foreach`, `data.select`.

- **The language has to be taught** in every prompt, next to a schema for every tool.
- **It cannot say much.** A computed value needs a special tool, a step that asks first cannot run per item, and there is no "only if".
- **Long goals fail.** One long request (find the biggest logs, count errors, check containers and disks, write and copy a report, repeat every weekday)
  got no valid plan in 2 of 2 tries (section 9.1).

Models already write Python well. If the plan is a short Python script, the language needs no teaching, and loops, conditions and calculations are
already in it. PAI turns the script into the tasks it runs today.

## 3. Goals and Non-Goals

### Goals

- G1. A script becomes ordinary `TaskSpec`s, run by the existing `DAGScheduler`, `TaskManager`, approvals, audit and traces.
- G2. Every tool and every device is known before anything runs, so the user can see the steps.
- G3. A value can go from any step to any later step, however far away.
- G4. Safe by construction: the script can do nothing except call the offered tools and compute with their results.
- G5. Switchable, off by default. Whatever a script cannot do yet is planned as JSON, as today.

### Non-Goals

- Running Python. The script is read, never given to `exec`, `eval`, a subprocess or a sandbox.
- Replacing the JSON planner. Both stay until measurements say otherwise.
- A step whose tool or device is chosen by a result. That stays the work of staged planning and agents.
- Libraries such as `pandas`. That would be a separate tool that asks first.

### Fixed decisions (by the owner, 2026-12-31)

| # | Decision |
|---|---|
| D1 | Python, not bash. A call on a device is `<device>.function()` |
| D2 | Tool names and devices are fixed when the script is compiled, never taken from a result |
| D3 | Plain Python parts run in a small interpreter of our own (ADR-0006) |
| D4 | The tool list is the **short** one: one line per tool, with types only for fields that are not text. Not Python classes |
| D5 | Order is kept only between steps on the same device. A declined step does not stop unrelated ones |
| D6 | Approvals are grouped: one question for reading, one for changing, one for a schedule. Single items can be unticked; valid for one run |
| D7 | Approving a schedule approves its fixed actions. Content may be untrusted; the path, device or recipient never may |
| D8 | `this_device` means the device the request came from |
| D9 | Later or repeating work is a function under `@at(...)` or `@every(...)` |
| D10 | Building order: straight scripts, conditions and read-only loops, loops that change things, schedules. JSON is the fallback at every step |

## 4. Current Implementation

| Need | Exists | Missing |
|---|---|---|
| Choose how to plan | `PlanningStrategy`, `StrategyRegistry`, reloadable | A `script` strategy |
| A checked step | `GoalDecomposer.fixed_task` builds one step through every normal check | - |
| Pass a value on | `$ref`, up to 12 per step and 64 KiB each | Values worked out from several results |
| Plain computation | `data.select`, `text.format`, `text.render_list` | Anything else |
| Once per item | `foreach`: read-only tools that never ask, one level, at most 20 items, 2 per plan | Several steps per item, steps that ask, "only if" |
| Order on the same file | `resources.py` adds `depends_on` between steps that touch the same path | Order that does not also mean "skip if it failed" |
| Skipping | A step is skipped when anything in its `depends_on` failed | "Not needed" as an outcome of its own |
| Untrusted values | `taint.py` follows `$ref` | Following values through a computation |
| Repeat later | One action, or a skill of fixed calls; an action with a `$ref` is refused | A small DAG on a schedule |

## 5. Proposed Design

### 5.1 Overview

```
goal ─► tool choice ─► model writes a script ─► check ─► compile ─► PlanVerifier ─► DAGScheduler ─► reply
        (existing)            ▲                   │         │         (existing)      (3 additions)
                              └── errors, max 2 ──┘         └─ not supported ─► JSON planner
```

New package `src/pai/planning/script/`. It does no I/O and never raises on a bad script; it returns errors.

| Module | Job |
|---|---|
| `catalogue.py` | Script name to capability (`server.ls` is `files.list`), and the short tool list for the prompt |
| `language.py` | The allowed syntax, functions and methods, in one place for the checker and the interpreter |
| `check.py` | Script to a list of errors with line numbers |
| `compile.py` | Checked script to `list[TaskSpec]` |
| `interpreter.py` | Works out the plain Python parts from the results so far |
| `models.py`, `errors.py` | Pydantic models; error codes as a `StrEnum` |

`planning/strategies/script.py` connects it to the planner. The prompt is `prompts/planning/script`, the model route `planner_script`.

### 5.2 The language

| Allowed | Refused, with what to write instead |
|---|---|
| Assignment, `if`, `for`, comprehensions, f-strings, `lambda`, small functions | `while` (use `for _ in range(20)` and `break`), recursion, classes |
| `try` / `except ToolError` | Other exceptions as control flow |
| `len max min sum sorted round int float str any all range enumerate zip`, methods of text, list and dict from a fixed list | `open` without a device, `eval`, `exec`, `getattr`, any name starting with `_`, `str.format` |
| `datetime`, `timedelta`, `json`, `math`, `re` | Every other import. An import of something already there is ignored |
| `print` for the answer, `ask("...")` when something is missing | - |

An empty script is an error, and so is a call that only reads and whose result is never used. (The trial accepted an empty script; that must not happen here.)

### 5.3 From script to tasks

Python's `ast` turns the text into a tree. Each tool call in it gets a number and becomes one task. What feeds a call decides its form:

| Arguments of the call | Compiled to |
|---|---|
| Written in the script, or computed only from such values | A plain task with the final values |
| One field of an earlier result, unchanged | A task with a `$ref`, exactly as today |
| Computed from results | A **code step** that works out the arguments, then the task |
| The call is under an `if` or in a `for` | A code step that returns a list of argument sets, then the task once per entry |

The last row covers conditions and loops with one mechanism, the existing `foreach`: an `if` gives a list with no or one entry, a `for` gives one entry per call. So "once
per item" and "only if" need no second engine. What changes: these steps no longer need the read-only rule once their approval is grouped (5.8), and they get a limit of their own (5.13), because today a plan may hold only 2 `foreach` steps.

```python
files = server.ls("/data/pai/logs", type="file")
top = sorted(files, key=lambda f: f.size)[-3:]
counts = {f.name: server.grep_count("ERROR", f.path) for f in top}
if sum(counts.values()) > 0:
    phone.notify("Server", f"{sum(counts.values())} errors")
```

| Task | What | Needs |
|---|---|---|
| `c1` | `files.list` on the server | |
| `p2` | code: up to 3 sets `{pattern, path}` | `c1` |
| `c2` | `files.grep`, once per set | `p2` |
| `p3` | code: no or one set `{title, message}` | `c1`, `c2` |
| `c3` | `notifications.send` on the phone, if there is a set | `p3` |

### 5.4 The code step

Following variables from line to line is not enough: scripts add lines to one list inside loops, between tool calls. So a code step does not run a cut-out
piece. It **replays the script from the top** with the results that already exist, and stops when it has the arguments of its call.

1. A tool call that has a result gives that result. It is never sent again.
2. A call without a result gives "unknown", and everything computed from it is unknown too.
3. If the wanted arguments, or a condition around them, are unknown, the step fails. It never guesses.
4. A failed or declined call raises `ToolError` only inside a `try`, or when its result is used.

Plain Python on the same input always gives the same output, so replaying is safe. `datetime.now()` is the time the plan started, in the user's time zone, and is stored with
the plan. A resumed plan therefore works out the same values from its stored results.

Which results a code step waits for is decided from the script: every call whose result can reach the arguments or a condition around them, including changes such as
`append`. Too many only costs some parallelism; too few ends in rule 3, never in a wrong value.

A code step is run by the scheduler itself, in a worker thread. It is not a capability, so no planner, agent, schedule or client can call it.

### 5.5 Data models

```python
class ScriptStepKind(StrEnum):
    PREPARE = "prepare"   # works out the argument sets of one call
    REPLY = "reply"       # works out what the script prints

class ScriptStep(BaseModel):
    kind: ScriptStepKind
    call: str | None      # the call it prepares, e.g. "c2"
    line: int             # line in the script, for the plan view, traces and /why
```

- `TaskSpec` gets `script: ScriptStep | None` and `after: list[str]`.
- `after` = wait until these steps have **ended**, whatever the outcome. `depends_on` keeps its meaning: wait, and skip when one failed.
- `NodeStatus` gets `NOT_NEEDED` for a call with an empty list. It counts as done, not as failed.
- `plan.metadata["script"]` keeps the text, its hash, the start time and the language version. No table is added.

### 5.6 Order

| Situation | Link |
|---|---|
| A task uses a computed or referenced value | `depends_on` its code step or producer |
| A code step reads results | `after`, because rule 4 of 5.4 decides what a failure means |
| A change follows any earlier step on the same device | `after` |
| A read follows an earlier change on the same device | `after` |
| `send` follows the write of the same file | `depends_on`: without the file there is nothing to send |
| Steps on different devices without shared values | None; they run at the same time |

### 5.7 Paths from results

Today a path must be written in the plan or come from a listing (`artifacts.py`). The same rule holds for a computed path. It is accepted only if it is

1. exactly a path that a listing on **that device** returned, or
2. a folder written in the script, plus a file name that such a listing returned.

Anything else, for example a path found inside a log file, fails with `path_not_from_listing`. The device still applies its own folder rules.

### 5.8 Approvals (phases 2 and 3)

| Question | When | Shows |
|---|---|---|
| Reading | Before the first step that asks | Places: folders, "logs of the exited containers", device by device |
| Changing | When every value is known | The exact calls: path, device, content, recipients |

- The answer is kept on the server for **this plan run only**, as a list of allowed calls: capability, device, and the exact values or the folder.
  `TaskManager.gate` looks there before it asks. Nothing is stored as a grant.
- A path outside the approved places, or any other value, asks again.
- Deleting, overwriting and anything that reaches other people get their own line, with every file or recipient. They cannot be hidden in a sum such as "5 changes".
- `shell.exec`, keyboard and mouse control and "ask before each use" plugins are never grouped. They ask alone, as today.
- Unticked = declined. A declined step is never tried another way.

Until phase 2, each step asks by itself, as today.

### 5.9 Schedules (phase 4)

`@every` / `@at` compile to one `schedule.create` with a small plan of its own.

- The approval lists its fixed actions. The stored plan is run later **without a model**. A changed script needs a new approval.
- Values may go from step to step. Text from files or pages may fill the parameters in `CONTENT_PARAMETERS`; an untrusted value anywhere else is refused when the schedule is made.
- Refused in a schedule: everything that asks every time (`BOUND_PARAMETERS`), and writing one device's data to another device, **whatever call does it**. In a
  trial the model was refused `send` and then wrote the file straight to the other device. That must not work.
- `this_device` becomes the real device when the schedule is made.

### 5.10 What the model is shown

- The short tool list (D4), only for the tools chosen by the existing capability retrieval:
  `df()  # list of {mount, total_gb: number, free_gb: number, used_percent: number} (only server)`
- Facts it cannot guess: `du` gives the biggest first, `cat` stops at 1 MB, a container's `status` is free text.
- The devices with their folders, and which one the request came from. Names, attachments and memory stay data blocks behind `PromptGuard`, as in today's prompt.
- When a refused script used a tool without its description, the description is sent with the errors.

`this_device`: from a browser without a device, PAI asks. If the device lacks the tool, PAI names those that have it. If the words do not fit ("this laptop", said on a phone), PAI asks.

### 5.11 Reply and what the user sees

- The plan shows the steps in script order with real device names, "for each ..." and "only if ...". The script itself is in the trace and the admin view.
- If every step succeeded or was not needed, the printed text is the answer, after the response guard. No extra model call.
- If a step failed or was declined, the reply is written by `chat.reply` from the real outcomes (GOAL CHECK). Otherwise a script could print "copied to
  the laptop" after the user said no.

### 5.12 Errors and fallback

| Situation | What happens |
|---|---|
| Mistake in the script | All errors at once, with line and hint; at most 2 corrections |
| Construct of a phase that is not built | JSON planner at once, no correction spent |
| Still wrong after 2 corrections, or an internal compiler error | JSON planner |
| A tool step fails while running | As today: retry rules, then repair or replan where switched on |
| A code step fails | `plan_error` with line and message; steps that need it are skipped |

The fallback happens only before the first step has run. After that nothing is planned twice.

### 5.13 Limits (proposed)

| Limit | Value |
|---|---|
| Script | 12,000 characters, 40 tool calls (the longest correct trial script had 5,674 characters) |
| Items per loop | `security.authorization.foreach_max_items` (20) |
| Loops and conditions around calls | 10 per plan, a new security setting (`foreach_max_per_plan` stays 2 for JSON plans; ADR-0004) |
| All tool calls of one run, loops included | 100 |
| One code step | 200,000 operations, 1 second |
| One value / all values | 256 KiB / 4 MiB, 10,000 list entries |
| One regular expression | 200 ms |

## 6. Security

| Risk | Rule |
|---|---|
| The script does something other than calling tools | Own interpreter with a fixed list; no files, network, environment or process exists in it |
| Escape through Python internals | No attribute starting with `_`, methods only from a list per type, no `str.format`, results are plain data and not Python objects |
| The server is blocked | Limits (5.13), worker thread, the `regex` package with a time limit instead of `re` (installed today only through another package, so it has to be declared), bounded widths in f-strings |
| A result chooses a tool, device, path or recipient | D2, 5.7; the denied families and parameters of `ref_denied` also refuse computed values |
| Untrusted text becomes trusted by a computation | A code step is tainted if any result it waits for is. A tainted value needs a fresh approval, as today |
| Untrusted text decides **whether** a step runs | The condition taints the step too, and the approval says "only if ..." |
| A grouped approval covers too much | Exact values or a folder, one run, never the kinds in 5.8 |
| A refusal is worked around | Same rule for every way to do the same thing (5.9); refusals are never corrected into another route |
| The model marks a step as harmless | Risk, confirmation and retries come from the manifest, never from the script |

## 7. Implementation Plan

Each phase is one or more pull requests, behind `orchestration.planning_strategy: script`, and each feature has its own switch.

| Phase | What | Done when | Status |
|---|---|---|---|
| P0 | **Measure first** (9.2): the JSON planner of today's main against the script checker, on the same goals. Nothing is built in PAI | The owner has seen the numbers and says yes | Pending |
| P1a | `language`, `interpreter`, limits, security tests | Every row of section 6 about the interpreter has a test | Pending |
| P1b | `catalogue`, `check`, prompt and route | The trial's rules pass as tests in the repository | Pending |
| P1c | `compile` for straight scripts, code steps, `after`, `script` strategy, fallback, reply | Straight goals run end to end against fakes; with the switch off nothing changes | Pending |
| P2 | `if`, read-only loops, `NOT_NEEDED`, the question for reading | Loops over tools that ask first show one question | Pending |
| P3 | Loops that change things, the question for changing | Unticking one item stops only what needs it | Pending |
| P4 | `@at`, `@every` | A schedule runs without a model and refuses the cases in 5.9 | Pending |
| P5 | `this_device`, new test goals that say "this device" | Each case in 5.10 is tested | Pending |

In the trial, 187 of 250 passing scripts were a straight line of steps or used no tool, 35 had a condition, 25 a schedule and 14 a loop.

Needed in the plugins: `files.grep` stops at 1,000 matches and skips files over 50 MB, so a true `grep_count` needs a count option (P2).

## 8. Implementation Status

Not started.

## 9. Testing and Validation

### 9.1 What the trial showed

54 `dev` goals of the tier runner, local model `Qwen3-32B-AWQ`, 5 runs each (JSON 3). Only tools and devices are checked, not values. No script was ever run.

| Version | Passed | Tokens in / out |
|---|---|---|
| JSON planner, prompt v1.3.23 | 134 of 162 (83%) | 18,282 / 394 |
| Python, short tool list | 246 and 244 of 270 (91%, 90%) | about 3,500 / 115 |
| The same with types and four stricter rules | 226 of 270 (84%) | 3,618 / 105 |
| Python, tools described as classes | 229 to 250 of 270 | 4,300 to 4,800 / 147 to 321 |

The long request of section 2 on `deepseek-v4-flash`: script valid in 6 of 6 runs after at most 2 corrections (by reading, 0 of the first 3 and 2 of the last 3 were fully right), JSON in 0 of 2 (without staged planning).

**These numbers do not prove that scripts are better:**

- The script prompt was tuned on the same goals; the JSON prompt was not.
- 15 of the 54 goals flip with small changes of the wording, and the 5 runs of a goal mostly agree. Differences of a few percent mean nothing.
- The JSON planner has improved since (ISS-0515, ISS-0517), and a shorter prompt (v1.4.1) with shorter tool texts (`compact_tool_text`) exists, off by default (ISS-0513).
- The held-out goals have not been used.

What is solid: a script needs far fewer tokens than the JSON plan did, and it can express the long request.

### 9.2 Measuring (P0 and before the default changes)

1. Freeze the script version. Both planners from the same commit, same model, same goals. JSON runs with its default prompt **and** with the shorter one, so that scripts are compared with the best JSON setup.
2. First the `dev` goals, then the **held-out** goals once. Held-out plans are not read and nothing is tuned on them.
3. The production model decides, not the local one. That costs money, so the owner is asked first, with an estimate.
4. Compare by goal, with a 95% interval. "Clearly better" means the interval does not include zero.

The script strategy may become the default only if it is not clearly worse on held-out goals, wrong plans that run without an error do not increase, and no safety test fails.

### 9.3 Tests

- **Interpreter:** each allowed construct against real Python on the same input; each refused one; each limit; known escapes.
- **Compiler:** script to expected tasks and links, including the health check script as a fixed example.
- **Replay:** a changed list inside a loop, a failed call inside and outside `try`, a missing result, resume with stored results.
- **Scheduler:** `after` with a failed step, an empty list, a declined item, taint through a code step and through a condition.
- **Switch off:** plans, prompts and stored records are the same as before.

## 10. Design Alternatives

| Alternative | Why not |
|---|---|
| bash (PAI-ORCH-013) | Similar score, but results are text that has to be cut apart, and quoting is easy to get wrong |
| Run real Python in a sandbox | A hole in the sandbox is a hole in the server; the steps are not known in advance |
| Run the script and make tasks as calls happen | Simpler, but the user sees the steps only while they run, and grouped approval is not possible |
| Cut the script into pieces instead of replaying | Shared lists and variables changed in loops make the cuts wrong in ways that are hard to see |
| Tools described as Python classes | About 40% longer, no better, and a small model copied the description into its script |
| The `paicall` project as it is | No loops or functions, and the model writes several programs one after the other, so there is no whole plan to approve |

## 11. Open Decisions

| Question | Recommendation |
|---|---|
| Are the tools chosen by PAI's capability retrieval or by an extra model call as in the trial? | Retrieval that exists. Measure it in P0, because the trial used the extra call |
| May a call in a loop use a result of the round before it? | Not at first: refused, JSON planner. It needs one round after the other |
| `docker.restart(c.name)` for each listed container? It is bound and may not take computed values today | P3, only with every name shown in the question, after a security review |
| Where does this come in the order of [assistant_direction.md](../assistant_direction.md)? | After P0; the numbers decide if it is worth moving ahead of other stages |

## 12. Known Limitations

- Steps of a loop run level by level: all first calls, then all second calls.
- A replay that waits for more results than needed loses some parallelism.
- A value over 64 KiB still cannot go into a parameter (`references.MAX_INLINE_BYTES`).
- Two planners have to be kept working until one is dropped.

## 13. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First design, from the discussion and trial of 2026-12-31 |
