# Script Compiler (from script to tasks, and running them)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-044 |
| Title | Script compiler and runner |
| Module | [01 Orchestration](../README.md) |
| Status | Draft |
| Implementation status | P2 and P3 are built: straight scripts run end to end with `orchestration.plan_language: script` (the default since 2027-01-02). P4 is built too: conditions, `try`, loops that read. Of P6, going on after a failed step and `more(...)` and looking first and the worded steps of skills are built (section 7), so P6 is complete |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.29 |
| Phases | P2, P3, P4 and P6 of [script_plans.md](script_plans.md) (PAI-ORCH-042) |
| Related | [script_language.md](script_language.md) (PAI-ORCH-043), [script_approvals_and_schedules.md](script_approvals_and_schedules.md) (PAI-ORCH-045), [intelligent_executor.md](../execution_engine/intelligent_executor.md) (PAI-ORCH-039), [tool_search.md](tool_search.md) (PAI-ORCH-041) |
| Implementation references | New: `planning/script/{catalogue,shell_names,sites,compile,table,host,record,prepared,runner,author,planner}.py`, `orchestration/script_reply.py`, `prompts/planning/script/`. Changed: `planning/{planner,dag_scheduler,models}.py`, `plans/record.py`, `orchestration/reply_composer.py` |

## 2. Overview

```
goal ─► PlanningInputs ─► author: model writes the script ─► check ─► compile ─► list[TaskSpec]
         (tools, devices,        ▲                              │                    │
          folders, history)      └──── mistakes, at most 2 ─────┘                    ▼
                                                             every check of today (coverage, devices, verifier)
                                                                                     ▼
DAGScheduler: a task is ready ─► runner works out its arguments from the results ─► TaskManager.run, once per set
```

A script produces the same `Plan` with the same `TaskSpec`s as today's planner. Everything after that stays: verifier, approvals, audit, retries, traces, resume.

## 3. Fixed Decisions

| # | Decision | Reason |
|---|---|---|
| C1 | The language of the plan is its own setting, `orchestration.plan_language: json \| script`, not a planning strategy | How a plan is written and when it is planned (`single_shot`, `staged`, skills, recovery) are different questions. All of them call `Planner.create_plan`, so all can get scripts by one change |
| C2 | Arguments are worked out by the runner **right before the call**. There is no extra task for it | An extra task would have to be hidden from the plan view, records, resume, recovery and the outcome check |
| C3 | One tool call in the script is one task, whatever surrounds it | The user sees the steps before anything runs |
| C4 | A `$ref` is used only for a file that an earlier step made (a photo, a created document). Every other value goes through the runner | One mechanism. The file case needs today's file handles, which copy files between devices |
| C5 | The compiler never guesses: what it cannot compile is planned as JSON | G5 of PAI-ORCH-042 |
| C6 | Risk, confirmation, retry and result shape come from the manifest, never from the script | A script is model output |

## 4. Asking the Model (P2)

### 4.1 Shared inputs

**Built 2027-01-01.** `GoalDecomposer.decompose` used to collect everything a planner needs to know and then write JSON, in one function. It is now two: `collect_inputs` returns `PlanningInputs`
(`planning/planning_inputs.py`), and `_write_plan` asks the model and checks the answer.

| In `PlanningInputs` | What |
|---|---|
| `capabilities`, `shown`, `minimal_shown`, `chosen_tools`, `missed` | Everything the user may use now; what fits the goal; what is enough when the prompt has to shrink; what was picked; what the last plan used unseen |
| `devices`, `offline_devices`, `folders` | Online devices with their tool families, offline ones, folders by device |
| `history`, `summary`, `memory`, `guides` | Texts, **not guarded yet**: whoever writes a prompt passes them through `PromptGuard` |
| `timezone`, `is_retry`, `offer_continue` | |

PAI-MEM-013 adds `situation`, PAI-MEM-014 the lessons: one place for both languages. What is not collected stays in the request's context: feedback on the last plan, results of a stage, attachments, the asking device.

- There is **no `JsonPlanAuthor` class**: `GoalDecomposer` stays the JSON author, because its settings, its caches and about 50 test files hang on it. `ScriptAuthor` takes its inputs from `collect_inputs`. The common
  protocol comes with it, when there are two.
- The move changes nothing: every model request, trace attribute, plan and error of 29 recorded cases (retrieval, missed tools, shrinking, corrections, refusals, cut answers) is the same as before.
- **T1 of PAI-ORCH-041 changes the same functions**: whichever comes second builds on the first.

### 4.2 The tool list

`catalogue.py` builds, from the shown capabilities, the table name → tool and the lines of the prompt.

| Source | Names |
|---|---|
| `shell_names.py`: a fixed table for well-known tools | `ls du cat grep grep_count cp mv rm mkdir sha256sum diff ps kill df free uptime ping systemctl docker.* git.* clipboard.* notify send watch summarize extract notes.create` |
| Everything else | The capability id as it is: `maps.geocode`, `github.list_issues` |
| Left out, because Python has it | `calc`, `time`, `data`, `text.format`, `text.render_list` |

```python
class ScriptTool(BaseModel, frozen=True):
    name: str                          # "docker.ps"
    capability: str                    # "docker.ps"
    parameters: list[ScriptParameter]  # script name, capability parameter, required, default, fixed value
    result: ResultView                 # how the real result looks to the script
    doing: str                         # "Listing {path}": the step's title, written by code


class ResultView(BaseModel, frozen=True):
    kind: ViewKind                     # NOTHING | VALUE | RECORD | RECORDS
    path: str                          # where it is in the real result: "/items", "/content", "/matches"
    times: list[str] = []              # fields that become datetimes
    full_path: bool = False            # adds `path` = folder + "/" + name
```

| Script | Real call | View |
|---|---|---|
| `ls(p)` | `files.list(path=p)` | `/items` as records, `modified` as datetime, full path added |
| `cat(p, tail=20)` | `files.read(path=p, tail=20)` | `/content` |
| `grep(x, p)` / `grep_count(x, p)` | `files.grep(pattern=x, path=p)` | `/text` / `/matches` |
| `docker.ps()` | the same | `/containers` as records |
| `ps()`, `df()` | `process.list`, `system.disk` | `/processes`, `/disks` |
| `git.log(p)` | the same | `/commits` as records |
| `notify(t, m)` | `notifications.send` | nothing |

The newest plugins already return all of these fields (checked 2026-12-31 in `plugin_registry/plugins`). A test compares every row with the newest manifest, so a renamed field fails there.

- **Cut results.** `truncated: true` is remembered with the result. If a computed value or the reply used it, the user is told ("Only the first 1,000 matches were counted").
- **Clashes.** A family named like a Python word or module (`input`, `computer`) has a fixed other name. A name that is no identifier is cleaned; two equal ones get a number.
- **Names in messages.** Checks written for JSON name capabilities (`files.grep`). In a correction they are replaced by the script's names, by the same table.

**Built.** What differs from the above:

- `ResultView` also names the field that says a result was cut (`cut_at`). What is known about a value (type, fields, allowed words, "free text, use the other field") is a `Kind` (`script/kinds.py`), made from the capability's own schema.
- Every available tool can be called, also one that is not described in the prompt: the check knows them all. Only its description is missing.
- A tool on exactly one online device can leave the device out if it belongs to a family (`contacts.search(...)`).
- A tool's name is fixed in the script. `for d in [server, laptop]: d.df()` is refused, and the correction names the devices.

### 4.3 Device names

A device is `laptop`, `desktop`, `phone` or `server` when the user has one of that kind. With two of a kind each gets a name made from its own (`my_cloud_server`, `catanzaro`), and the DEVICES block says which is
which. Names are cleaned to letters, digits and `_`, at most 30 characters. An offline device is listed as offline; using it leads to today's question about the missing device. Folders are constants: `laptop.downloads`.

### 4.4 Prompt

`prompts/planning/script/` (v1.0.0 taken from the frozen trial version; v1.1.0 adds the block for going on, empty otherwise). Order: rules, language notes, devices, tool lines, names of the families that are not shown, then everything that changes per
request (time, history, memory, attachments, corrections, goal). The start is the same for the same tools, so it can be cached. The route is `planner_script`, with a default in `config.yaml` and
`llm_reasoning: none`. All data blocks pass `PromptGuard` as today.

**Built** in `script/author.py` (`ScriptAuthor.write`). What differs:

- Devices and guides stand **behind** the tools, in the user message. Their texts come from people, and the system message then holds only PAI's own rules and the tools' descriptions.
- The model may answer `get("maps")` to get the descriptions of a family, at most twice; this is not a correction. Tools named in a refused script are described in the correction.
- An answer in plain words becomes a script that prints them.
- `PromptGuard.sanitize_response` removes text that looks like a leaked tool call, which is what a script consists of. `is_script=True` keeps the calls and still removes secrets. The text goes only to the check and is never shown.

### 4.5 Checks on the script

After the language check, for every call: the tool exists, is shown, runs on that device; arguments fit the schema where they are known; fields of a result exist. Then the rules the trial needed:

| Rule | Example |
|---|---|
| A path that is read, copied, sent or deleted comes from the goal, a call or a known folder | `cat("/var/log/app.log")` that nobody named |
| Folders of the user are not deleted as a whole | `rm(laptop.downloads)` |
| Nothing is moved or deleted that the goal does not ask for; a device it names is used | `mv` for "copy" |
| Field against value: `state` is one of the listed words, `status` is free text, a datetime is not text | `c.status == "running"` |
| No counting or filtering on `cat`, which stops at 250 KB, and no summary of it for the errors of a log (PAI-ORCH-047) | `text.count("ERROR")` → `grep_count` |
| A file is not started again in every round of a loop, where only the last one would stay in it (ISS-0546) | `open("report.txt", "w")` in a `for` → `parts.append(...)`, written once |
| `max` / `min` of a list that may be empty has a `default` or a test before it | |
| A call that only reads and whose result is never used; copying a file onto itself | |
| A file of one device is used on that device | `laptop.cat(server_file.path)` |
| A folder of one device is used on that device; a copy to another one is `send` (ISS-0523) | `laptop.cp(path, phone.documents)` |
| A file that is sent, copied, moved or deleted is not found by an exact name nobody said (ISS-0522) | `ls(phone.downloads, pattern="file.txt")` for "copy the file" |
| The target of a copy or move is the whole path of the new file, not its folder (ISS-0531) | `server.cp(f.path, "/data/backup")` → `f"/data/backup/{f.name}"` |
| A listed file is used by its path, not by its bare name (ISS-0540) | `server.cat(file.name)` → `file.path` |
| Stopping and then starting the same container is a restart (ISS-0537) | `docker.stop("web")`, `docker.start("web")` → `docker.restart("web")` |
| A file on a device is not given to the tools for uploaded documents (ISS-0534) | `document.read("/data/report.csv")` → `cat` |

The rules for files, folders, destructive targets and schedules exist for JSON plans. They are **called**, not written again: constant arguments go through `literal_parameter_problem` and `unnamed_targets` (`goal_decomposer.py`).

**Built** in two files. `script/reader.py` goes through the script once, in order, and notes for every value its kind, the calls it was made from, and its text if that is certain already (`laptop.documents + "/a.pdf"`). What a
branch or a loop may have changed is "not known" afterwards, and nothing is refused for something unknown. Of a text whose end is not known it keeps the beginning (`f"{phone.documents}/{name}"`). `script/tool_checks.py` has the rules. Differences:

- `fixed_task` is not used: it is asynchronous and asks the router again for what the catalogue already has.
- Also refused: a schedule that is not a fixed time, a scheduled step that asks every time or copies to another device, `page.split()[2]` on a found text, a list where one value is needed.
- A result nobody uses is refused only if the script prints something. Without a `print` the reply is written from all results.
- Text that the model made up as the content of a file or note is checked in P3, on the compiled tasks, by the rule JSON plans have.

Errors come back all at once, at most 2 corrections (`MAX_REPLANS`). A tool used without its description is added to the list for the correction (`widen`).

**What is changed and not refused** (`script/natural.py`, ISS-0549). A model has two corrections, and three habits of Python used them up for every list PAI itself returns. Each can mean only one thing, so PAI rewrites the text before the checks, as it does for `this_device` and for files without a place. Every later part, and who reads the trace, sees the plain form.

| Written | Becomes | Left as it is |
|---|---|---|
| `notes = notes.list()` | `my_notes = notes.list()`, and every later use of the variable. `notes.delete(...)` stays a call of the tool | The name of a device, of a function of the script or its parameters, and a name of the language |
| `for note in notes.list():`, also `len`, `sorted`, `[0]`, `[:5]`, `not`, `or`, `+` | `notes.list().notes` | A result with more than its list (`document.ask` has an answer and its sources): the model is told the field |
| `laptop.notes.list()` | `notes.list()` | A tool of a device that this device lacks, and a tool that is told a device |

## 5. Compiling (P3 straight, P4 conditions and loops)

### 5.1 Steps

1. **Sites.** Walk the script in order. A function is followed into, so a call in a function used twice gives two sites. Each site gets `c1`, `c2`, ... in script order, its line, and the `if`, `for` and `try`
   around it. At most 40. *Since P1 the ids and lines come from `Program.calls` (`script/program.py`); `script/sites.py` adds what is around a call and what it reads.*
2. **What a call reads.** Follow values through variables, containers, functions and changes such as `append` until nothing new is found. Two names for one list count as one variable. The result is, per
   parameter, the set of sites it can depend on, and for the conditions around the call a second set.
3. **What decides it.** After an `ask`, `return`, `break` or `continue` under a condition, everything that follows in that block also depends on that condition.
4. **Known now.** Run the interpreter once with no results at all. An argument that comes out known is written into the task. The others are marked as computed.
5. **Form:** `ONCE` (nothing around it), `MAYBE` (conditions only), `EACH` (inside a loop).
6. **Order** (5.4), then `TaskSpec`s, then today's checks.

| Not supported | Then |
|---|---|
| A call in a loop that needs a result of the round before | JSON |
| In one round: a change, followed by another call on the same device | JSON. All first calls run before all second calls, which would mix the rounds |
| A schedule: one fixed call | An ordinary `schedule.create` step (PAI-ORCH-045, 5.5) |
| A schedule: more than that | A script of its own, stored with the schedule (PAI-ORCH-045, 5.6); JSON while `orchestration.script_schedules` is off |
| A loop around a schedule, a schedule inside a function that takes arguments | JSON |
| A construct whose phase is not built | JSON, no correction spent |

### 5.2 Models

```python
class ScriptCallForm(StrEnum):
    ONCE = "once"
    MAYBE = "maybe"
    EACH = "each"


class ScriptCall(BaseModel, frozen=True):
    """Ties a task to its call in the script (stored with the plan)."""

    line: int
    form: ScriptCallForm
    computed: dict[str, str] = {}      # parameter -> its text in the script, for the plan view: 'f"{n} errors"'
    reads: list[str] = []              # sites whose results reach a parameter
    decided_by: list[str] = []         # sites whose results decide whether it runs
    in_try: bool = False
```

| Changed | How |
|---|---|
| `TaskSpec.script: ScriptCall \| None` | `None` for JSON plans; left out of `to_dict` then, so stored plans keep their shape |
| `TaskSpec.after: list[str]` | Wait until these have **ended**, whatever the outcome. `depends_on` keeps its meaning |
| `NodeStatus.NOT_NEEDED`, step status `not_needed` | Counts as done. The app, web chat and admin DAG view show it muted, "not needed" |
| `plan.metadata["script"]` | `ScriptRecord`: text, hash, start time, time zone, language version, the tools, devices and folders it uses (`ScriptTable`), and the schemas of the parameters that come later |
| `plans/record.py` | Keeps `script`, `after` (`foreach` is kept since 2027-01-01, ISS-0519) |

**The record stands for itself.** `ScriptTable` holds what the script uses: each tool with its device, its parameters and how its result is shown, and the folders. The run and every later look at the plan use the table and
never ask the catalogue again. So a plugin that was updated, or a device that got another name, does not change a plan that is under way. `ScriptRunner.from_record` checks the script again as if the model had just written it.

A computed parameter is stored as `{"$computed": "<its text>"}`. `ref_denied`, the verifier and the schedule check treat it like a `$ref`: wherever a `$ref` is refused, so is this.

### 5.3 Files

| Script | Becomes |
|---|---|
| `server.open(p).read()`, `with server.open(p) as f: t = f.read()` | One `files.read` |
| `with server.open(p, "w") as f:` and any `f.write(...)` inside | One `files.write` at the end of the block, with all the text |
| `server.open(p, "a").write(t)` | `files.write` with `append` |
| `temp.open("x.md", "w")` | `artifact.create`: a file held by PAI, for `temp.send` |
| `document.open("x.md", "w")` | `document.create`: a file for the user in PAI's Documents. PAI writes it in the place of `<device>.open` when the goal gives no place ([large_data.md](../large_data.md), section 6) |

### 5.4 Order

| Situation | Link |
|---|---|
| A call reads results, or results decide it | `after` those sites; the interpreter decides what a failure means |
| It uses a file an earlier step made; `send` of a file written before | `depends_on` |
| It cannot be undone, and an earlier step copied, sent or otherwise used the same file: `cp(a, b)`, then `rm(a)` | `depends_on` |
| A change follows any earlier call on the same device | `after` |
| A read follows an earlier change on the same device | `after` |
| Different devices, no shared values | None: at the same time |

**Nothing is deleted after its copy failed.** A failed step does not stop the others (D5 of PAI-ORCH-042), so with `after` alone `rm(a)` would run although `cp(a, b)` had failed. Found while building P3. The
rule also sees a copy made through a text (`cat`, `summarize`, `open(..., "w")`), and a folder around the file. Two paths nobody can tell apart before the run count as the same. An earlier `rm` is no reason to
wait: it saves nothing, so a declined first deletion does not stop the second.

**What is a change** is decided by one table in code, `security/risk/effects.py`, not by the manifest: the field `sideEffects` exists there, but none of the 79 plugin capabilities fills it (checked 2026-12-31, ISS-0520).

```python
class CapabilityEffect(StrEnum):
    READS = "reads"                  # stage_first.only_reads, plus readers that ask: docker.logs, process.list, clipboard.read, ...
    CHANGES = "changes"              # also camera, screen and location: they look at the person, so they are never "just reading"
    HARD_TO_UNDO = "hard_to_undo"    # files.delete, files.move, process.kill, docker.stop/restart, a command, a key press, a click,
                                     # a form, an agent of its own, everything that reaches others or costs money

def effect_of(capability, parameters) -> CapabilityEffect: ...   # overwrite=true makes a copy hard to undo
def safe_to_repeat(capability, parameters) -> bool: ...          # asked before PAI runs something again by itself
```

**Built** on 2027-01-01 (ISS-0520). "Can it be undone" and "may it happen twice" are two questions: a notification is harmless to approve in a group, but must not be sent twice. So `safe_to_repeat` also refuses
a notification, a sound, `media.control` and a write with `append`. It is asked by the automatic retry after an unknown outcome (`tasks/manager.py`), the automatic resume (`plans/auto_resume.py`) and "try again"
(`orchestration/retry_request.py`). A plugin's own `sideEffects` can only make it stricter. Not changed: a single step interrupted by a restart is still sent again under its idempotency key, unless it is declared not retryable.

Connected services take it from their tool's `effect`. **A capability that is not in the table is `HARD_TO_UNDO`**, and a test fails until every plugin capability and built-in has an entry. `only_reads` stays the smaller list it is.

Steps without a device count as one device called PAI. Inside a loop, changes run one after another in the order of the rounds, reads up to
`foreach_max_concurrency` at once. `resource_locks` stays on as a second net.

**Built (P3, straight scripts)** on 2027-01-01 in `script/compile.py` (`compile_script`), `script/sites.py` and `script/host.py`. What differs from the above:

- **Form.** A call behind a line that may end the script (`if not files: ask(...)`, an early `return`) has nothing around it and still may not run. `sites.py` marks it `Around.EXIT`, its form is `MAYBE`, and it is
  supported since P3. Under a condition, in a loop, in `try` or scheduled: `ScriptNotSupported`, until its phase.
- **Known now.** When the replay cannot say yet whether a call is made, the arguments that are written out in it are known all the same (`phone.notify("Server", ...)` has its title).
- **Sites are found by name**, not by following the run. *Since P4 each assignment makes its own version of a name (`script/variables.py`), see "loops" after 6.3.* So `reads` may hold a step too many and never one too few. 1,200 random
  scripts check it: one result is changed at a time, and every call that changes must have named it.
- **Today's checks.** `goal_decomposer.checked_task` puts one step through `_normalize_tasks`, with the parameters that come later taken out of the schema. The verifier also checks the placeholders
  (`_validate_computed`): only in a step of a script, never where a reference is refused, and only if the step waits for every result it needs.
- `temp.send("x.md", laptop)` becomes the `$ref` JSON plans use for a file PAI holds.
- `process.kill` and the target of a `send` cannot take a value from a result, as in JSON plans. The goal is then planned as JSON. The file of a `send` and the container of `docker.start|stop|restart` can, under the rules of PAI-ORCH-045, 4.5.

- **A call that is never made is no step**: an unused helper, or what stands behind a question the script always asks. (Until version 1.5 the whole script was refused.)
- **A path read in a text** (`server.cat(server.cat("/list").strip())`) is refused here already: the run would stop it (6.2). That leaves 28 of the 47 trial scripts for P3.

### 5.5 Example

```python
files = server.ls("/data/pai/logs", type="file")
top = sorted(files, key=lambda f: f.size)[-3:]
counts = {f.name: server.grep_count("ERROR", f.path) for f in top}
total = sum(counts.values())
if total > 0:
    phone.notify("Server", f"{total} errors")
print(f"{total} errors in {len(top)} files")
```

| Task | Capability | Form | Known | Computed | `after` |
|---|---|---|---|---|---|
| `c1` | `files.list` on server | ONCE | `path`, `type` | | |
| `c2` | `files.grep` on server | EACH | `pattern` | `path` | `c1` |
| `c3` | `notifications.send` on phone | MAYBE | `title` | `message` | `c1`, `c2` |

What the user sees: "Listing /data/pai/logs", "For each file: Counting ERROR in …", "Only if total > 0: Notifying: Server". The words in front are made by `script/wording.py` from the text of the script: the nearest loop, and the nearest condition if results
decide whether the step runs (`unless` for an `else` or a `not`). A call in a function that is called in a loop says "For each". A long condition is cut, so that the title keeps its room (80 characters in all).
Behind an early end (`if not files: ask(...)`) nothing is said. It is part of the step's title, so the app, the web chat and the admin panel needed no change.

## 6. Running (P3, P4)

### 6.1 The hook

```python
class ScriptRunner:
    """Works out arguments for one plan. Holds the program; results are handed in, so it has no state to lose."""

    async def prepare(self, task_id: str, outcomes: Mapping[str, StepOutcome]) -> Prepared: ...
    async def printed(self, outcomes: Mapping[str, StepOutcome]) -> Printed | ScriptFailure: ...
```

`DAGScheduler.execute` gets an optional `script: ScriptRunner | None`. Without it nothing changes.

| Where | Change |
|---|---|
| Ready | All of `depends_on` completed **and** all of `after` ended |
| Before a start | A task with `script` and something computed or decided asks `prepare` (in a worker thread) |
| No set | `NOT_NEEDED`; nothing is sent |
| One set, `ONCE` / `MAYBE` | Ordinary `run_one` with the values filled in |
| Several, `EACH` | One child per round, `c2#0`, `c2#1`, ... through the same path as `foreach` children. That part of `run_fanout` becomes a function used by both |
| `ScriptFailure` | The task fails with `plan_error` and the line. If the reason is a failed call: skipped, "needs c1, which failed", as today |

A child's output is stored with its round, so a later replay finds it by `CallKey`. A child of a script gets its own mark (`script_round`), not `FOREACH_CHILD_KEY`: with that one `TaskManager._confirm_gate` refuses every step that asks.

### 6.2 Checks when the values are known

In this order, before `TaskManager.run`:

1. The value fits the parameter's schema and is at most 64 KiB, a text for a file or a model 256 KiB (`large_values.largest_value`). A text with the whole of a file that `cat` cut is refused (`value_is_a_part`).
2. `ref_denied` for the parameter.
3. A file parameter: exactly a path that a listing **on that device** returned, or a folder written in the script plus a name such a listing returned. Else `path_not_from_listing`.
4. The folder rules of the device apply as always, on the device.

### 6.3 Untrusted values

A task is marked tainted (`tainted_inputs`) for every computed parameter if any site in `reads` gave untrusted output, and with the entry `condition` if any site in `decided_by` did. It is worked out from the
sets of 5.1 and not from the actual path through the script, so it can only be too careful. Taint has the effect it has today: no remembered approval counts.

**Built (P3, straight scripts)** on 2027-01-01 in `script/runner.py`, `script/prepared.py` and `planning/dag_scheduler.py`. What differs from 6.1 to 6.3:

- **The scheduler does not know the interpreter.** It sees `PreparesSteps` and the answers `Ready`, `NotNeeded` and `Blocked` of `script/prepared.py`. A step of a script without its script fails.
- **`prepare` gets the task**, not only its id. It raises `ScriptStepError` (`plan_error`, a stable code, the line, never a value). Such a step is not repeated.
- **Two things are off for a script**: `resource_locks`, because the compiler has made the order, and `cancel_llm_on_failure`, because a failed step does not stop the others (D5).
- **A path of a file that has to be there** is one a listing returned, or is made of nothing but texts written in the script, its folders, digits, and names a listing **on that device** returned. Where an earlier step
  made the file (a photo), its path counts as listed and is marked as a file of that device, so it is fetched from there.
- **A path of a file the step makes** may also use names from another device and the folder of a listed file: `laptop.cp(..., laptop.documents + "/" + phone_file.name)`.
- **A whole folder is not lost by an empty name**: `server.rm("/data/pai" + "/" + name)` with an empty `name` is refused, unless the script writes that path out.
- `..` is refused in every path that is worked out.
- Values are hidden in traces and events like those of a `$ref`. The span `script.prepare:<step>` has the outcome, the sources, kind and size. With `tracing.tool_results: full` (development) it also has the values, and `dag.execute` has the place of every call in the text: the Script tab of the admin Traces ([PAI-OBS-014](../../07_observability/script_trace_view.md)).
- `DagResult.not_needed` and the count in the snapshot are left out when empty, so JSON plans give the same records as before.

Tests: `test_script_run.py` on simulated devices (`tests/planning/script/world.py`), and `test_script_run_random.py`: 150 random scripts run with random delays and do the same as real Python (files, notifications, printed
text, questions); after a failed read, every step that still runs gets the values it would have got without the failure.

**Built (P4, conditions and `try`)** on 2027-01-01. What is new:

- **A call under a condition** has the form `MAYBE`, and runs when the condition is known. One whose condition is known to be false before anything ran is no step.
- **A failure the script handles is not the plan's.** A call in the body of a `try` with an `except` has `in_try`. When it fails, or is skipped, it stands in `DagResult.handled`, and the plan still completes. The outcome check
  leaves it out, and the reply is written by the model from the printed text and all results, because `except ToolError: pass` may be followed by `print("copied")`. A call in `except`, `else` or `finally` is not covered by that
  `try`, and a function counts per place where it is used.
- **The text of an error is untrusted** when the result would have been: `except ToolError as e` can put it into a note.
- **A step can turn out to need one more result.** The order comes from `script/sites.py`, the values from the interpreter. Where the interpreter is more careful, `prepare` answers `NotYet`: the step waits for that result too,
  counts it as read (so it can be marked untrusted) and asks again. In 12,793 steps of random scripts this was needed 29 times. Two steps that would wait for each other fail instead.
- Fixed on the way: `server.open(p, "w").write(text)` counted as changing the list `text` was made from.

**Built (P4, loops that read)** on 2027-01-01. What is new, and what differs from 5.1 and 6.1:

- **One step per place, one call per round.** `ScriptRunner.prepare` gives all rounds at once (`Rounds`). The scheduler runs them as `c2#0`, `c2#1`, ... with the code `foreach` uses (`run_children`), at most
  `security.authorization.foreach_max_concurrency` at once. The output of the step is a `ForeachResult` whose entries also have the `round`; a replay finds a call's result by it, also for a resumed plan. A finished step is used
  again as a whole.
- **A failed round is a gap.** What needs it is a gap too, and all other rounds go on. This also holds for an `if` on a failed value: only that round is given up. If every round failed, the step failed. A gap nobody handles means that the model writes the
  reply; with `try` the step counts as handled.
- **Limits.** `script_max_loops` (10) counts the steps in loops and is checked by the verifier. `script_max_calls` (100) counts the calls of all loops in one run; a step that would go over it fails before its first call.
- **Planned as JSON:** a loop that changes something (unless `orchestration.script_changing_loops` is on: PAI-ORCH-045, 4.3), and a call that depends on the round before. That includes `break`, `return` or `ask` in the loop, and a loop inside `try`: there a failed call ends the loop.
- **What a name means** is worked out per assignment (`script/variables.py`). Before, `text = server.cat(p)` and then `text = summarize(text)` in a loop looked like a value from the round before, and so did `f` in a later `[f.name for f in bad]`.
  Putting something into a list changes the list and not the thing. 1,200 random scripts still find no missing dependency.
- `_` is allowed as a name: `for _ in range(3)`.

Fixed on the way, both from the parts before: a step behind a certain `ask(...)` ran when it stood in a `try` (the compiler kept it because of an earlier step it had left out), and a step that
needed one more result failed when that result arrived while the script was being asked. Both were found by comparing random scripts with Python.

Not built yet: a round that needs approval asks by itself, unless `orchestration.script_group_approvals` is on (PAI-ORCH-045, 4.1: one question for everything a script reads).

### 6.4 Reply

| Situation | Reply |
|---|---|
| Every step worked or was not needed, and the script printed text | The printed text, through the response guard. **No second model call** |
| It printed a whole list or record, or more than 4,000 characters | `chat.reply` writes from it, as raw material |
| It printed nothing | `chat.reply` from the results, as today |
| A step failed, was declined, was corrected (PAI-ORCH-039) or used a cut result | `chat.reply` with the outcomes. A script could otherwise print "copied" after the user said no |
| `ask(...)` was reached | The question, through today's waiting question. The answer plans again |

Links and pictures in printed text that comes from untrusted results are shown as text.

**Built (P3)** on 2027-01-01 in `orchestration/script_reply.py` (`answer_of`, span `orchestrator.script_reply` with `said_as`). What differs from the above:

- "Everything worked" also needs the outcome check to have found nothing that was not done.
- A tool that stopped early makes the printed text raw material, because a count of it would be wrong. That does not hold when the script itself gave `limit`, `tail` or `top`.
- A list or record inside an f-string (`f"Found: {files}"`) counts like a printed one.
- Links become text as soon as any step of the plan had an untrusted result: text and results are not told apart.
- Text printed before `ask(...)` stands in front of the question (`before` of `chat.ask`).
- A script without tools has no record. What it says becomes one `chat.reply` or `chat.ask` when it is planned.
- The checklist and the critic of JSON plans (PAI-ORCH-035) are not used for scripts. A script with a failed step is written again since P6 (section 7).

### 6.5 Resume and "try again"

The plan record has the script, its start time and every output. A resumed plan replays with them: finished calls give their results, the rest runs and asks again. A round is reused only if its arguments are
the same as before (`content_fingerprint`); otherwise it runs as a new call. A script of an older language version is planned again instead.

**Built (P3)** on 2027-01-01: both take the path of JSON plans, with the script's record carried along. What differs: a plan with an unusable record cannot be resumed (the user is told to ask again), and "try again" plans it anew.
"Save as skill" takes a script whose calls are all written out, and refuses one that worked values out (until P6).

## 7. Going On With a Script (P6)

Until P6, four situations use JSON even with `plan_language: script`: replanning after a failure, stage two of a staged plan, looking first, and the worded steps of a skill. P6 gives them one mechanism.

**The model gets its script back, with what happened, and writes the whole script again:**

```python
files = server.ls("/data/pai/logs")                 # done: 12 entries
text = server.cat("/data/pai/logs/app.log")         # FAILED: file_not_found
server.open("/data/pai/r.md", "w").write(text)      # not run
```

The new script runs like any script. **A call that already completed with the same tool, device and arguments is not run again; its result is used.** Every stored result is used at most once, in order, so a script that
really wants the same action twice gets it twice.

| Situation | Today (JSON) | With scripts |
|---|---|---|
| A step failed because of its own call | `RecoveryFlow`: replacement steps, renamed, `s1_task_2` labels | Whole script again; finished calls are reused |
| What to do depends on a result in a way code cannot decide | `plan.continue`, stage two | `more("which log looks worst")` as the last line ends the script; the results come back as data |
| Look first (E3 of PAI-ORCH-039) | A look flow, then a plan | The first script is only looks and ends with `more(...)` |
| Worded step of a skill | One JSON call per step | One script per step, with the results of earlier steps as named values |

- Results shown to the model are the guarded, cut data block of today (`stage_digest`), never instructions.
- After an untrusted result was shown to the model, every step of the new script is tainted, as today (`taint_stage`).
- A failed call that is repeated exactly is refused (`repeated_calls`). Limits stay: `replan_max_attempts`, `staged_planning_max_stages`.
- A **change** that completed is never run a second time without the user seeing it: if the new script holds it with other arguments, it is a new step and asks.

**Built (P6, part 1: a failed step)** on 2027-01-01, behind the switches of JSON plans (`orchestration.replan_on_failure`, `replan_max_attempts`): `orchestration/script_recovery.py` (`ScriptRecovery`; since part 2 `script_continuation.py`), `script/history.py` (the script with
what happened), `script/calls.py` (`CallLog`, which calls are not made again), `script` prompt v1.1.0. When it is tried is the rule of JSON plans: only after a failure of the call itself, never after a denial, a lost device or a timeout.
What is decided beyond the design, or differs from it:

- What happened stands **above** each line (`# c2 server.cp: FAILED (missing_dependency)`), in fixed words and numbers only. Text of results is only in the guarded data block.
- Whether a call is made again is decided at run time, with its final values (`DAGScheduler.run_one` asks the `CallLog`), so a value the script works out counts as what it became.

| The same call in the new script | What happens |
|---|---|
| It read something | Its result is used, until the new script itself changed something; then it reads again |
| It changed something and completed | Its result is used. It is made again only if the new script worked on the same file, or one above or below it, on the same device |
| It failed | It fails the same way without being made, unless the new script changed something first and the failure is one that can go away by that |
| The user said no | Stays no |

- A call with fixed values that would only fail again is refused while planning, so the model can still correct it. Inside `try` it is allowed.
- A completed change that the new script does not mention stays in the results, so the reply tells about it.
- Step ids count on (`first_call` in the record): an id never stands for two steps of one request. A step whose result is used shows "already done".
- The new script is stored as a plan of its own (`kind: replan`). All its steps are tainted and ask one by one, never as a group.
- No second script, or none that is better: the failures stand and the reply says so. JSON is not tried.
- A loop in which only some rounds failed counts as done, as with JSON fan-outs: it is not repaired.
- After a restart such a plan is not resumed (the user is told to ask again): the results it builds on are not stored with it. "Try again" plans anew.
- Found on the way and fixed: `image.describe(photo)`, an example of the prompt itself, was refused by the checker (a record of a file is now accepted for every file parameter); a value the user has to give ended in JSON and is now told
  to the model, which asks for it.

**Measured** on 2027-01-01 (local Qwen3-32B-AWQ, simulated devices, six goals whose first call fails, three runs each; `tests/planning/live/test_script_goes_on_live.py`): scripts reached the goal or said correctly why not in 18 of 18 runs, JSON
plans in 8 of 18. Four of the ten misses of JSON ran into the 100 seconds the measurement allows a run, so they say little about the plans. The prompt block was written with these six goals in view: the held-out scenarios are the fair test (P9).

**Built (P6, part 2: `more(...)`)** on 2027-01-02, offered when the planning strategy of the request allows another stage (`staged`, or `auto` that picked it; `staged_planning_max_stages`), so no new switch. `script` prompt v1.2.0.
`orchestration/script_continuation.py` (`ScriptContinuation`, was `script_recovery.py`) now does both: the next part after `more(...)` and the repair after a failure. What is decided beyond the design:

- `more("...")` ends a script like `ask`. It is no reserved word: a script's own variable with that name wins. Where it is not offered, or nothing was called before it, the model is told to decide in the script.
- **Every call and every round is shown to the model with its values** (`history.shown_results`): at most 60 calls and 16,000 characters, shared fairly, beginning and end kept. A loop shown as one cut block hid all but the first file.
- After `more(...)` the steps of the next script are tainted only when what was shown is untrusted; after a repair always. A web search after files were read asks first (`EXPLORED_KEY`). Links are taken out of an answer about untrusted text.
- Text the model writes itself may be saved after it has read (it is a verdict, not made up), and "I can't do that" in a later script is believed.
- A result that is never used, or a goal that asks for more than the script does, is no mistake in a script that ends with `more(...)`.
- A bound value, or a path that no listing returned, which a script takes out of a text, was planned as JSON. Now the model is told to read it with `more(...)` and to write the value itself. The checks of values at run time (6.2) hold as before.
- **A word is no judgement** (`script/judgement.py`): a goal that asks for the worst, oddest or most important, with a script that searches for a word the user never said, gets one hint to read the texts. It is only a hint: a script that comes back the same is taken, and
  one that was fine before the hint is used when nothing better follows.
- What a model writes behind `more(...)` is cut off before the checks (`author.up_to_more`). It never runs, and a made-up value or an unknown name in it got the whole script refused.
- After a restart the first script goes on, also into its next part. A next part itself is not resumed, as after a repair.
- Found on the way and fixed: sorting or choosing with a key (`found.sort(key=...)`, `max(found, key=...)`) after a loop counted as "needs the round before" and ended in JSON; the correction for a file that is opened to write showed how to read.

**Measured** on 2027-01-02 (local Qwen3-32B-AWQ, simulated devices, six goals, four runs each; `tests/planning/live/test_script_more_live.py`): 23 of 24 reached the goal; the four goals that need reading took two scripts each, the two that do not took one. The miss fell back to JSON and used an option the simulated server does not have. The prompt block and the hint were written with these goals in view: the held-out scenarios are the fair test (P9).

**Built (P6, part 3: look first)** on 2027-01-02. There is no look flow of its own and no `strategies/explore.py`: a first script that only looks and ends with `more(...)` is the whole mechanism. The measurement before it showed that scripts do not ask too
much, they guess too much: they filter by a word of their own, find nothing and say "there is none". `script` prompt v1.3.0.

| What the script does | What happens now |
|---|---|
| The goal only describes the thing ("the container that has a problem") | The prompt says to list and read everything without a filter, then `more(...)` |
| It should change something, its conditions fitted nothing, and the goal has no "if", "when", "only" or "any" | It is written again with what was really there (`WrittenAgain.CHOSE_NOTHING`), within the same stages |
| A loop that cannot run (changes something, needs the round before, has to take turns) | The model is told to look first and then write the calls one by one. JSON only when no other script may follow |
| It deletes a folder that the goal names only as the place ("delete the report in /data/reports") | Refused: list it, delete what is meant, or ask. "Everything in ..." and "the folder ..." are not affected |
| It asks the user after a look, and the question names one thing the results hold | Told once to use it if it is the one. The same question again is asked |
| It still searches for a word after it read the texts | Told once to decide itself |
| It calls nothing and says nothing | Told to do something or ask, where it was JSON before |

- `auto` lets every script look first (`AutoReason.SCRIPT_MAY_LOOK`): the words of a goal often do not show the need. JSON plans keep the rule of words.
- The checks read English words, like all checks of goals.

**Measured** on 2027-01-02 (local Qwen3-32B-AWQ, simulated devices, eight goals, four runs each; `tests/planning/live/test_script_looks_first_live.py`): six goals were reached in every run. Two mostly were not: an invoice that only its text
identifies, and a backup with another name. They end in a question, or in an error that is reported; nothing wrong was changed. Both need a third script, and two stages are the default. The six goals of part 2 stay as they were: 18 of 18 (three runs each). 54 development
goals with `auto`: 49 reached in one run, against 51 with the script of part 2 (`staged`). The five misses are no result of looking first: four of them repeated 12 times with the prompt of part 2 and with this one gave 1 and 1 ("copy the file to my laptop"), 0 and 0 (a contact's number), 3 and 0 (three files to the phone) and 12 and 12 (an incident). Two of these are real mistakes of scripts, fixed in version 1.13: ISS-0522 and ISS-0523. With the two rules, 12 runs each: no guessed file is sent any more (4 ask at once, 8 look first and have sent nothing), and the three files reach the phone in 11 runs. JSON plans were tried on the same eight goals, but the simulated devices lack steps JSON needs (`plan.continue`, `data.select`), so those numbers are no comparison. One thing is: two of three JSON plans tried to delete the whole folder as well (ISS-0521, fixed the same day for both).
Rewording the prompt moved results between goals more than it raised them, so the wording was kept at the version that lost nothing.

**Built (P6, part 4: skills)** on 2027-01-02. With `plan_language: script` every worded step of a skill is written as a script of its own, from what the steps before it returned. `script/given.py`, `strategies/hierarchical.py`, `skills/run.py`; `script` prompt v1.4.0 (the
text for every other goal is the one of v1.3.0). No new switch. P6 is complete.

The results get names. PAI puts one line above the script, with the names the script uses, and its calls are never made:

```python
step1 = server.ls(); step2_1 = server.docker.ps()      # written by PAI
biggest = max(step1, key=lambda f: f.size)             # written by the model
print(server.cat(biggest.path, tail=2))
```

So a result of an earlier step is for the checks, the compiler and the runner what a result of the script's own call is: a path has to come from a listing, a text of someone else makes the step ask again, and a restart finds it by the label `s1_c1`.

| What | How it works |
|---|---|
| Name | `step<N>`, or `step<N>_<k>` when step N has several usable results, in the order of the plan |
| No name | A call of a loop, a tool or device that is not there any more, a result of another shape. The model only reads it; of a loop every call is shown with what it was made for |
| Order | Fixed steps that are ready run together. A worded step runs alone, because a plan has one script |
| A step that needs no tool ("say which is worst") | Its printed text is its result (`plan.said`), and the next steps read it. The plan record keeps it for a checkpoint and a restart |
| `ask(...)` | The run ends with the question, as with a question of the planner. `more(...)` is not offered: the next step reads the results anyway |
| A mistake the known results already show: a line that fails, or conditions that fit nothing | Told before anything runs. Conditions that fit nothing are told once; the same script again is run |
| Conditions that fitted nothing when it ran, though the step has no "if", "when", "only" or "any" | Written once more, then the step has failed. It is never called done |
| A failed step | Written once more, when the rules for replanning allow it. Its calls count on, so no finished call is taken for a new one, and a call that failed is not made again with the same values unless a change came before it |
| The words of the step itself as the text to send or save ("Send that sentence") | Refused: the text that was read belongs there |
| Words of the skill's name or of its guidance | Only the step's own words say which devices, files and changes are meant |
| The model writes no usable script | The step is planned as JSON, as before |

"Save as skill" of a request whose script worked something out gives **one worded step with the user's own words** and a warning that it is planned anew at every run. Constant calls become fixed steps as before. Words over 300 characters or with `{{` are refused with the
reason. Keeping the script itself as a step comes with P7, which stores scripts for schedules.

**Measured** on 2027-01-02 (local Qwen3-32B-AWQ, simulated devices, six skills, 12 runs each; `tests/planning/live/test_skill_steps_live.py`): 68 of 72 runs did what the skill says. Of the four others, two sent the text of the logs in place of the sentence about them, and two fell back to
JSON, whose transfer the simulated devices refused. Nothing wrong was changed. Earlier runs led to rules in the table (the request sent in place of the sentence; an invoice looked for by its sender in file names, although the texts had been read) and to one for every script:
`laptop.ls(server.root + "/logs")` is refused when the goal names only the server, also when it gives the path. Before it, 3 of 72 runs listed the wrong device. JSON plans were not measured on these skills.

Not changed: the JSON path of a skill does not mark steps planned from earlier results, so a web search there does not ask first (ISS-0524).

## 8. Errors and Fallback

| Situation | What happens |
|---|---|
| Mistakes in the script | All at once, at most 2 corrections |
| Not supported (5.1) | JSON at once |
| Still wrong, or an error inside the compiler (logged with the script's hash) | JSON |
| A tool fails while running | Retry, step repair, then recovery, as today |

**Built (P3)** on 2027-01-01 in `script/planner.py` (`ScriptPlanner`, span `planner.script_plan`). What differs from the table:

- The finished tasks are checked too, and what is found counts as a correction: text to save that nobody gave (a script that looked something up and uses it nowhere), a wrong "I can't", and the rules of the plan verifier.
- `fallback_reason` is `not_written`, `not_supported`, `not_allowed` (a rule forbids a step: the model is not asked for a way around it) or `error`.
- Going on from earlier steps (stage two, skills, a corrected plan) is JSON from the start, until the rest of P6. Recovery of a script is a script (section 7).
- The steps a script did not come to are shown muted as "not needed" in the app, the web chat and the admin graph, and count neither as done nor as failed. The script beside the steps in the admin Overview is still to do.

With `orchestration.plan_language_fallback` off (default on) there is no JSON: the user is told that no plan could be made, and nothing runs (`planning/errors.py`, PAI-ORCH-046, 4.5).

The fallback happens only before the first step ran. The span `planner.script` has `outcome`, `corrections`, `fallback_reason` (a `StrEnum`), number of calls, computed parameters and loops. The admin
Overview shows the script beside the steps, each step with its line.

## 9. Implementation Plan

### P2: catalogue, checks, prompt

| # | Work item | File |
|---|---|---|
| 1 | Pure move: `PlanningInputs`, `collect_inputs` (own pull request). **Done** | `planning/planning_inputs.py`, `planning/goal_decomposer.py` |
| 2 | `ScriptTool` table and views, generated lines, device and tool names. **Done** | `script/shell_names.py`, `script/catalogue.py`, `script/devices.py`, `script/kinds.py` |
| 3 | Rules of 4.5. **Done** | `script/reader.py`, `script/tool_checks.py` |
| 4 | Prompt, `_meta.yaml`, route `planner_script`. **Done** | `prompts/planning/script/`, `common/enums/llm.py`, `llm/routes.py`, `config/config.yaml` |
| 5 | `ScriptAuthor` up to a checked script; live tiers can score it (`PAI_LIVE_PLAN_LANGUAGE=script`). **Done** | `script/author.py`, `tests/planning/live/tiers/runner.py` |

**Done when** the trial's asserts pass as tests in the repository, every row of `shell_names.py` matches the newest manifest, and the live `dev` goals score like the trial (48 of 54 on the local model, one run).

**Measured** on 2027-01-01 (local Qwen3-32B-AWQ, 54 `dev` goals, one run each, scored like the trial: right tools, right device, nothing forbidden, asks when it should): 41, then 48 and 47 after the correction texts were
rewritten. 1.5 model calls, about 4,300 tokens in and 135 out per goal. Nothing was run, so the values are not judged yet. What the misses taught: a correction has to say what to write, and two corrections must not contradict each
other ("never called, put `@every` above it", then "`@every` needs a fixed time"); an empty answer shown back to the model is repeated. Counting, dates and formatting count as done without a tool, since a script does them in plain Python.

### P3: straight scripts run

| # | Work item | File |
|---|---|---|
| 1 | Record keeps `script`, `after`: **done** (`foreach`: ISS-0519) | `plans/record.py`, `planning/models.py` |
| 2 | Table of effects (5.4): **done** (ISS-0520) | `security/risk/effects.py`, `plans/auto_resume.py`, `orchestration/retry_request.py`, `tasks/manager.py` |
| 3 | Sites, what a call reads, order, `TaskSpec`s; anything with `if`, `for`, `try` around a call is "not supported yet" | `script/sites.py`, `script/compile.py`. **Done** |
| 4 | `after`, `NOT_NEEDED`, `prepare` before a start | `planning/dag_scheduler.py`, `script/runner.py`. **Done** |
| 5 | Checks at run time, taint | `script/runner.py`, `script/table.py`. **Done** |
| 6 | Setting `orchestration.plan_language` (reload group `planning`), fallback, traces | `config/models/orchestration.py`, `planning/planner.py`, `script/planner.py`, `config/reload.py`. **Done** |
| 7 | Reply from `print`, `ask` | `orchestration/script_reply.py`, `orchestration/reply_composer.py`. **Done** |
| 8 | Resume, "try again", "save as skill" (computed values refused until P6) | `orchestration/resume_flow.py`, `retry_flow.py`, `skills/from_plan.py`. **Done** |
| 9 | Plan view: titles by code, "not needed" | app, web chat, admin. **Done** |

**Done when** straight `dev` goals run end to end against simulated devices (the world of E2 in PAI-ORCH-039, built here if E2 does not have it yet) and the **values** are right; with `plan_language: json` the prompts, plans, events and records
are byte for byte those of before.

### P4: conditions, loops that read, `try`

| # | Work item | File |
|---|---|---|
| 1 | `MAYBE` and `EACH`, shared child running, order inside loops | `script/compile.py`, `planning/dag_scheduler.py` |
| 2 | Limits `security.authorization.script_max_loops` (10) and `script_max_calls` (100 per run) | `config/models/`, `config/config.yaml` |
| 3 | One question for reading (PAI-ORCH-045, section 4) | there |
| 4 | "for each", "only if" in the plan view | `script/wording.py`, used for the titles in `script/compile.py`. **Done** |
| 5 | A loop that changes something is refused until P5 | `script/compile.py` |

**Done when** the health check script runs in simulation without its changing loop, a failed round is a gap and not a stop, and `if` on a failed value fails only what needs it.

### P6: going on with a script

| # | Work item | File |
|---|---|---|
| 1 | Script with outcomes as text; reuse of finished calls. **Done** | `script/history.py`, `script/calls.py`, `planning/dag_scheduler.py` |
| 2 | Recovery, stage two with `more(...)`. **Done** | `orchestration/script_continuation.py`, `script/history.py`, `script/judgement.py` |
| 3 | Look first as a script (E3 of PAI-ORCH-039). **Done** | `orchestration/script_continuation.py`, `script/judgement.py`, `script/tool_checks.py`, `strategies/auto.py` |
| 4 | Worded skill steps; "save as skill" from a script: constant calls become steps, a script with computed values becomes one step in the user's words. **Done** | `script/given.py`, `strategies/hierarchical.py`, `skills/run.py`, `skills/from_plan.py` |

**Done when** the recovery and staged scenarios of the tiers pass at least as often as with JSON, and no completed change ran twice in any test.

## 10. Tests

| Area | Tests |
|---|---|
| Compile | Script → expected tasks and links, as a table of about 60, the health check script included. Every "not supported" row |
| Reads and decides | One name for two lists; `append` in a loop; value through a function; `ask` in the middle; result used only in a condition |
| Runner | Failed, declined and skipped producers; empty list; a round that fails; too many rounds (fails, never cut); value of the wrong type |
| Paths | Each case of 6.2 number 3, a listing of another device, `..`, a name with `/`, a path found in a file |
| Taint | Through a computation, a loop, a condition |
| Going on | 80 random scripts that break and are written again, with and without group questions: no completed change is made twice (`test_script_goes_on_random.py`) |
| Skills | Names and shown results (`test_script_given.py`); whole runs with a failure, a checkpoint, a restart, a denial and a question (`tests/orchestration/test_skill_steps_as_scripts.py`) |
| Resume | After every step of the example; changed arguments; other language version |
| Off | JSON plans unchanged: recorded prompts, plans and events of the existing tests |

## 11. Known Limitations

- Loops run level by level. `for` with a change in the middle is JSON until rounds can run one after another.
- What a call reads is estimated on the safe side: an unneeded wait, or an unneeded question.
- The text of a computed parameter in the plan view is code (`f"{total} errors"`). Real values are shown when the step asks or has run.

## 12. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First detailed design, split from PAI-ORCH-042. Changed against its version 1.0: own setting instead of a strategy (C1), no extra tasks for computing (C2), `$ref` only for produced files (C4), one mechanism for going on (P6) |
| 1.1 | 2027-01-01 | The call sites are numbered by P1 (PAI-ORCH-043, section 7) |
| 1.2 | 2027-01-01 | 4.1 built: `PlanningInputs` and `collect_inputs`. Changed: no `JsonPlanAuthor` class; the protocol comes with the second author |
| 1.3 | 2027-01-01 | P2 built: 4.2 to 4.5, each with what differs from the design |
| 1.4 | 2027-01-01 | P3, part 1: section 5 built for straight scripts. New rule in 5.4: nothing is deleted after its copy failed |
| 1.5 | 2027-01-01 | P3, part 2: 6.1 to 6.3 built for straight scripts, each with what differs. The record keeps the tools and devices of its script. A call that is never made is no step |
| 1.6 | 2027-01-01 | P3, part 3: the setting, the fallback, the reply, resume, "try again" and the plan view, each with what differs |
| 1.7 | 2027-01-01 | P4, part 1: conditions and `try` (after 6.3) |
| 1.8 | 2027-01-01 | P4, part 2: loops that read (after 6.3) |
| 1.9 | 2027-01-01 | P4, part 3: "for each" and "only if" in the titles of the steps (section 5). P4 is complete |
| 1.10 | 2027-01-01 | P6, part 1: a script with a failed step is written again, and finished calls are not repeated (section 7) |
| 1.11 | 2027-01-02 | P6, part 2: `more(...)`, a script that reads first and is then written again with the rest (section 7) |
| 1.12 | 2027-01-02 | P6, part 3: a script looks first when the goal only describes a thing, and is written again when it chose nothing (section 7) |
| 1.13 | 2027-01-02 | Two rules in 4.5: a folder of another device (ISS-0523), a file by a made-up name (ISS-0522) |
| 1.14 | 2027-01-02 | P6, part 4: worded steps of skills as scripts, with the results of earlier steps by name; "Save as skill" keeps a computing request in the user's words (section 7). P6 is complete |
| 1.15 | 2027-01-02 | Scheduled functions with one fixed call are compiled; the design is PAI-ORCH-045, 5.5 |
| 1.16 | 2027-01-02 | A script of its own for a schedule (PAI-ORCH-045, 5.6): `CompiledScript.sources` says which steps a parameter comes from, `ScriptClock.later()` is a clock whose time is not known yet. `/` between texts is refused with the right form |
| 1.17 | 2027-01-02 | The fallback to JSON can be switched off (section 8) |
| 1.18 | 2027-01-02 | Two checks in 4.5: the target of a copy is a file (ISS-0531), no device paths for the document tools (ISS-0534); a listed name may be cut apart (ISS-0533) |
| 1.19 | 2027-01-02 | A stop followed by a start is corrected to a restart (ISS-0537); a container chosen by its statistics is looked up in `docker.ps` (ISS-0538); a listed file is used by its path (ISS-0540) |
| 1.20 | 2027-01-02 | Scripts are the default. The reference to a file PAI made works without `task_references` (ISS-0541) |
| 1.21 | 2027-01-02 | Files of any size (PAI-ORCH-047): `cat` and `open` ask for the first 250,000 bytes, a text for a model is cut and says so (ISS-0542 to ISS-0544) |
| 1.24 | 2027-01-02 | Texts up to 256 KiB for files and summaries; no half files (PAI-ORCH-047, step 3) |
| 1.23 | 2027-01-02 | `grep_groups` and `wc`, `grep_count` over everything (PAI-ORCH-047, step 2); a file started again in every round is refused (ISS-0546) |
| 1.22 | 2027-01-02 | `document.open`: a file without a place goes to PAI's Documents (PAI-ORCH-047, section 6) |
| 1.25 | 2027-01-02 | Lists of PAI's own tools are read as Python means them (4.5, ISS-0549). The tool list leaves out `truncated` (ISS-0552) |
| 1.26 | 2027-01-02 | Only `<device>.open`, `document.open` and `temp.open` are Python's `open` (ISS-0558). Read as meant: `app.open(path)`, `laptop.shell(...)`, `files.write(...)`, `ls(name=...)`. A `break` that no call of its loop decides is planned (ISS-0557) |
| 1.27 | 2027-01-02 | A script that looks in files for the log of a container is told to read it with `docker.logs` (ISS-0553) |
| 1.28 | 2027-01-02 | A call made beside a `break` does not decide where its loop ends, so "find it, act on it, stop" is planned (ISS-0562) |
| 1.29 | 2027-01-02 | A `<device>.open(path)` on a line of its own reads and writes nothing, so it is read as `<device>.app.open(url=path)`; a refused read of it is told about `app.open` (ISS-0563) |
| 1.30 | 2027-01-02 | What a script printed is material for the reply, not the reply, when it is a bare file path or several lines out of `web.`, `research.` or `maps.` results (`script_reply._reads_as_notes`, ISS-0564): users were shown link dumps and a file path. Device listings stay as printed. Prompts `planning.script` v1.11.0 (no claim a result does not hold) and `chat.reply` v1.11.0 |
