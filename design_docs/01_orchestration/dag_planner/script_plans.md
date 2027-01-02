# Script Plans (the model writes Python, PAI compiles it to the task DAG)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-042 |
| Title | Script plans |
| Module | [01 Orchestration](../README.md) |
| Status | Draft |
| Implementation status | In progress: P1 to P9 are built; scripts are the default since 2027-01-02 (`orchestration.plan_language: script`; `json` goes back), by the owner's decision and without a run on the production model (PAI-ORCH-046, 4.6). P10 is open. All phases are designed; the owner decided on 2026-12-31 to build. A trial checker exists outside the repository |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.23 |
| Detailed designs | [script_language.md](script_language.md) (PAI-ORCH-043), [script_compiler.md](script_compiler.md) (PAI-ORCH-044), [script_approvals_and_schedules.md](script_approvals_and_schedules.md) (PAI-ORCH-045), [script_takeover.md](script_takeover.md) (PAI-ORCH-046) |
| Replaces | [shell_script_planner_design.md](shell_script_planner_design.md) (PAI-ORCH-013, never built): same idea, with Python instead of a shell |
| Related | [planning_strategies.md](planning_strategies.md) (PAI-ORCH-031), [task_references_design.md](task_references_design.md) (PAI-ORCH-011), [foreach_fan_out.md](foreach_fan_out.md) (PAI-ORCH-006), [data_dependent_plans.md](data_dependent_plans.md) (PAI-ORCH-034), [resource_locking.md](resource_locking.md) (PAI-ORCH-026), [plan_tiers_live.md](plan_tiers_live.md) (PAI-ORCH-033), [scheduled_actions.md](../task_scheduler/scheduled_actions.md) (PAI-ORCH-010) |
| Related ADRs | [ADR-0006](../../99_architecture_decisions/ADR-0006-plan-scripts-run-in-own-interpreter.md) (proposed with this design), [ADR-0003](../../99_architecture_decisions/ADR-0003-fan-out-registered-aggregators-only.md), [ADR-0004](../../99_architecture_decisions/ADR-0004-fan-out-security-settings.md) |
| Implementation references | Existing: `planning/{models,dag_scheduler,foreach,references,taint,artifacts,resources}.py`, `planning/strategies/`, `planning/goal_decomposer.py` (`fixed_task`), `tasks/manager.py`. New: `planning/script/`, `prompts/planning/script/` |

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
- G5. Switchable, off by default until P9 (on since 2027-01-02). Whatever a script cannot do yet is planned as JSON, as today.

### Non-Goals

- Running Python. The script is read, never given to `exec`, `eval`, a subprocess or a sandbox.
- A step whose tool or device is chosen by a result. That stays the work of staged planning and agents.
- Libraries such as `pandas`. That would be a separate tool that asks first.

### Fixed decisions (by the owner, 2026-12-31)

Changing one needs a new version of this document first. Each detailed design has further ones of its own.

| # | Decision |
|---|---|
| D1 | Python, not bash. A call on a device is `<device>.function()` |
| D2 | Tool names and devices are fixed when the script is compiled, never taken from a result |
| D3 | Plain Python parts run in a small interpreter of our own (ADR-0006) |
| D4 | The tool list is the **short** one: one line per tool, with types only for fields that are not text. Not Python classes |
| D5 | Order is kept only between steps on the same device. A declined step does not stop unrelated ones |
| D6 | Approvals are grouped: one question for reading, one for changing, one for a schedule. Single items can be unticked; valid for one run |
| D7 | Approving a schedule approves its fixed actions. Content may be untrusted; the path, device or recipient never may. One exception: a file that is only read may come from a listing of an approved folder |
| D8 | `this_device` means the device the request came from |
| D9 | Later or repeating work is a function under `@at(...)` or `@every(...)` |
| D10 | Building order: straight scripts, conditions and read-only loops, loops that change things, schedules. JSON is the fallback at every step |
| D11 | Building does not wait for the measurement. The measurement decides when scripts become the default |
| D12 | Code that nothing uses any more after the switch is removed (PAI-ORCH-046, section 5) |

## 4. Current Implementation

| Need | Exists | Missing |
|---|---|---|
| Choose how to plan | Planning strategies, reloadable; all go through `Planner.create_plan` | A choice of the language the plan is written in |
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
goal ─► tools chosen ─► model writes a script ─► check ─► compile ─► checks of today ─► DAGScheduler ─► reply
        (existing)            ▲                    │         │                            │
                              └── mistakes, max 2 ─┘         └─ not supported ─► JSON     └─ before each call: work out
                                                                                            its values from the results
```

| Part | What it does | Design |
|---|---|---|
| Language and interpreter | Which Python is allowed; works out values from the results so far; limits | [PAI-ORCH-043](script_language.md) |
| Catalogue, checks, prompt | `server.ls` is `files.list`; what the model is shown; rules such as "no guessed paths" | [PAI-ORCH-044](script_compiler.md), section 4 |
| Compiler | Script to tasks and their order | [PAI-ORCH-044](script_compiler.md), section 5 |
| Runner | Values, conditions and loops while the plan runs; reply; resume | [PAI-ORCH-044](script_compiler.md), section 6 |
| Going on with a script | After a failure, for a second stage, to look first | [PAI-ORCH-044](script_compiler.md), section 7 |
| Approvals, schedules, `this_device` | One question instead of many; `@every`, `@at` | [PAI-ORCH-045](script_approvals_and_schedules.md) |
| Fit with the assistant stages, default, removal | Joint order; when JSON goes; what is deleted | [PAI-ORCH-046](script_takeover.md) |

### 5.2 The idea in one example

```python
files = server.ls("/data/pai/logs", type="file")
top = sorted(files, key=lambda f: f.size)[-3:]
counts = {f.name: server.grep_count("ERROR", f.path) for f in top}
if sum(counts.values()) > 0:
    phone.notify("Server", f"{sum(counts.values())} errors")
```

This becomes three tasks, known before anything runs: list the folder, count per file, notify if there is something to say. Right before a task starts, PAI goes through the script **from the top** with the results it
has. A finished call gives its result and is not sent again; what is not known stays "not known" and is never guessed. So conditions, loops and sums need no code of their own in the scheduler.

### 5.3 Switches

| Setting | Default | From phase |
|---|---|---|
| `orchestration.plan_language` (`json`, `script`) | `script` since 2027-01-02, `json` before | P3 |
| `orchestration.script_changing_loops` | on since 2027-01-02, off before | P5 |
| `orchestration.script_group_approvals` | on since 2027-01-02, off before | P4 |
| `orchestration.script_schedules` | on since 2027-01-02, off before | P7 |
| `security.authorization.script_max_loops`, `script_max_calls`, `security.script.*` | 10, 100, PAI-ORCH-043 section 8 | P1, P4 |
| `orchestration.plan_language_fallback` | on | P9 |

## 6. Security

The detailed designs hold the full tables. The rules everything rests on:

| Risk | Rule | Where |
|---|---|---|
| The script does something other than calling tools | Own interpreter with a fixed list; nothing else exists in it | PAI-ORCH-043, 9 |
| The server is blocked or runs out of memory | Limits checked before a large value is made | PAI-ORCH-043, 8 |
| A result chooses a tool, device or recipient | D2; `ref_denied` also refuses computed values | PAI-ORCH-044, 6.2 |
| A result chooses a path | Only one a listing on that device returned | PAI-ORCH-044, 6.2 |
| Untrusted text becomes trusted by a computation or a condition | Taint follows both | PAI-ORCH-044, 6.3 |
| A grouped approval covers too much | A group only answers existing single approvals | PAI-ORCH-045, 4 |
| A refusal is worked around | Same rule for every way to do the same thing | PAI-ORCH-045, 5.2 |

A security review is part of P1, P4 and P5.

## 7. Implementation Plan

| Phase | What | Design | Switch | Status |
|---|---|---|---|---|
| P0 | Compare the frozen trial with today's JSON planner on the same goals | 046, 4.1 | | Local run done (046, 4.1); production model: left out by the owner |
| P1 | Language, interpreter, limits | 043 | none, nothing uses it | Built 2027-01-01 |
| P2 | Shared planner inputs (own pull request), catalogue, checks, prompt | 044, 4 and 9 | none, only live tests use it | Built 2027-01-01 |
| P3 | Straight scripts run end to end; reply, records, fallback | 044, 5, 6 and 9 | `plan_language` | Built 2027-01-01 |
| P4 | Conditions, loops that read, `try`, one question for reading | 044, 9; 045, 4.1 | `script_group_approvals` | **Built** |
| P5 | Loops that change things, one question for changing | 045, 4.2 to 4.5 | `script_changing_loops` | Complete |
| P6 | Going on with a script: recovery, second stage, look first, skills | 044, 7 | | Complete |
| P7 | `@at`, `@every` | 045, 5 | `script_schedules` | Complete: one fixed call (045, 5.5), whole scripts (045, 5.6), the screens of the app (045, 5.7) |
| P8 | `this_device` | 045, 6 | | Complete |
| P9 | Decide the default | 046, 4.2 | `plan_language_fallback` | Scripts are the default since 2027-01-02, decided by the owner without the production comparison (046, 4.6) |
| P10 | Remove what nothing uses any more | 046, 5 | | Pending |

Order beside the assistant stages: PAI-ORCH-046, section 3. In the trial, 187 of 250 passing scripts were a straight line of steps or used no tool, 35 had a condition, 25 a schedule and 14 a loop, so P3 already covers most requests.

**How to start a phase** (also for a new session): read this document, the design of the phase with its fixed decisions, and `AGENTS.md`; branch from the newest `origin/main`; build the work items in their order; every row of the security table and
the "Done when" line has a test; then update the status here and in the detailed design, `INDEX.md`, `ISSUES.md`, and run `python3 design_docs/validate.py`. If the code shows that a design is wrong, change the document first and ask the owner.

The trial code (`handoff-bash-plans/p0/`, outside the repository) shows the wording of the prompt and of every correction. It is a source to read, not code to copy: it only checks, and it is written as an experiment.

## 8. Implementation Status

P1 and P2 are built and used by the live tests only (section 7). Found while designing: stored plans lost their `foreach` (ISS-0519) and actions of plugins were never recognised as "cannot be undone" (ISS-0520); both fixed 2027-01-01.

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
- The JSON planner has improved since (ISS-0515, ISS-0517), and a shorter prompt (v1.4.1) with shorter tool texts exists, off by default (ISS-0513). On today's code the median prompt is 2,434 tokens for a script, 11,762 for JSON and 4,922 for the short JSON setup (PAI-ORCH-046, 4.1).
- The held-out goals have not been used.

What is solid: a script needs about half the prompt tokens of the best JSON setup and a fifth of the default one, and it can express the long request.

### 9.2 What follows

P0 and the conditions for the default are in PAI-ORCH-046, section 4. The tests of each phase are in its detailed design.

## 10. Design Alternatives

| Alternative | Why not |
|---|---|
| bash (PAI-ORCH-013) | Similar score, but results are text that has to be cut apart, and quoting is easy to get wrong |
| Run real Python in a sandbox | A hole in the sandbox is a hole in the server; the steps are not known in advance |
| Run the script and make tasks as calls happen | Simpler, but the user sees the steps only while they run, and grouped approval is not possible |
| Cut the script into pieces instead of replaying | Shared lists and variables changed in loops make the cuts wrong in ways that are hard to see |
| Tools described as Python classes | About 40% longer, no better, and a small model copied the description into its script |
| The `paicall` project as it is | No loops or functions, and the model writes several programs one after the other, so there is no whole plan to approve |

## 11. Decisions on the Open Questions (by the owner, 2026-12-31)

| Question | Decision |
|---|---|
| Is the interpreter of our own accepted (ADR-0006)? | Yes |
| Remove the unused re-exports and `constrain_plan_output` first (046, 5.1)? | Yes. Done 2026-12-31 |
| May a computed path go into `transfer.send`, a listed name into `docker.*` (045, 4.5)? | Yes, with the conditions there; asks every time |
| May a schedule read a file that a listing of an approved folder returned (045, 5.2)? | Yes, reading only. This is the one exception to D7 |
| Are the tools chosen by the existing capability retrieval or by an extra model call, as in the trial? | The existing one; P2 measures both on the `dev` goals |
| May a call in a loop use a result of the round before? | Not at first: JSON. Looked at again after P6 |

## 12. Known Limitations

- Steps of a loop run level by level: all first calls, then all second calls.
- A value over 64 KiB cannot go into a parameter, except a text for a file or a summary (256 KiB, PAI-ORCH-047).
- Two planners have to be kept working until P10.

## 13. Change History

| Version | Date | Change |
|---|---|---|
| 1.23 | 2027-01-02 | `replan_on_failure` and `script_schedules` are on by default (PAI-ORCH-046, 4.8) |
| 1.22 | 2027-01-02 | Scripts are the default (PAI-ORCH-046, 4.6) |
| 1.0 | 2026-12-31 | First design, from the discussion and trial of 2026-12-31 |
| 1.1 | 2026-12-31 | Every phase designed in four documents of its own; this one is the overview. The owner decided to build now (D11) and to remove unused code (D12). Changed: the language is a setting and not a strategy; values are worked out right before a call instead of in extra tasks; a `$ref` only for files a step made; new phase P6 (going on with a script), P9 (default) and P10 (removal) |
| 1.2 | 2026-12-31 | The owner decided the open questions (section 11) |
| 1.3 | 2027-01-01 | P1 built; what changed against its design is in PAI-ORCH-043, section 12 |
| 1.4 | 2027-01-01 | P2 built; what changed against its design is in PAI-ORCH-044, section 4 |
| 1.5 | 2027-01-01 | P3 built; what changed against its design is in PAI-ORCH-044, sections 5, 6 and 8 |
| 1.6 | 2027-01-01 | P4: conditions, `try`, loops that read (PAI-ORCH-044) and one question for reading (PAI-ORCH-045, 4.1) built |
| 1.7 | 2027-01-01 | P4 complete: "for each" and "only if" in the titles of the steps |
| 1.21 | 2027-01-02 | What the comparison found is mended (ISS-0529 to ISS-0536). On goals nobody worked on, scripts do not meet the conditions for the default yet (PAI-ORCH-046, 4.4) |
| 1.20 | 2027-01-02 | P9, part 1: both languages compared by what is done in the end, and the switch for the fallback (PAI-ORCH-046, 4.3 to 4.5) |
| 1.19 | 2027-01-02 | P8: `this_device` (PAI-ORCH-045, 6) |
| 1.18 | 2027-01-02 | P7, part 3: the screens for scheduled scripts (PAI-ORCH-045, 5.7). P7 is complete |
| 1.17 | 2027-01-02 | P7, part 2: a whole script on a schedule (PAI-ORCH-045, 5.6) |
| 1.16 | 2027-01-02 | P7, part 1: a scheduled function with one fixed call becomes an ordinary schedule (PAI-ORCH-045, 5.5) |
| 1.15 | 2027-01-02 | P6, part 4: worded steps of skills are written as scripts (PAI-ORCH-044, section 7). P6 is complete |
| 1.14 | 2027-01-02 | P6, part 3: a script looks first instead of guessing (PAI-ORCH-044, section 7) |
| 1.13 | 2027-01-02 | P6, part 2: a script may end with `more(...)`, read its results and be written again (PAI-ORCH-044, section 7) |
| 1.12 | 2027-01-01 | P6, part 1: a script with a failed step is written again (PAI-ORCH-044, section 7) |
| 1.11 | 2027-01-01 | P5 complete: names from a result in `send` and `docker.*` (PAI-ORCH-045, 4.5) |
| 1.10 | 2027-01-01 | P5, part 2: the dialogs for several steps in the app and the web chat (PAI-ORCH-045, 4.2) |
| 1.9 | 2027-01-01 | P5, part 2: one question for several steps that wait, server side (PAI-ORCH-045, 4.2) |
| 1.8 | 2027-01-01 | P5, part 1: loops that change something (PAI-ORCH-045, 4.3) |
