# Script Approvals, Schedules and `this_device`

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-045 |
| Title | Grouped approvals, scheduled scripts and `this_device` |
| Module | [01 Orchestration](../README.md) |
| Status | Draft |
| Implementation status | Complete: the question for reading (4.1, `orchestration.script_group_approvals`) and loops that change something (4.3, `orchestration.script_changing_loops`) are built; both are on since 2027-01-02. One question for several steps (4.2) is built as well: server, app (both looks) and web chat. Names from a result in bound actions (4.5) are built too, so P5 is complete. P7, part 1: a scheduled function with one fixed call becomes an ordinary schedule (5.5). Part 2: a whole script on a schedule (5.6, `orchestration.script_schedules`, on by default since 2027-01-02). Part 3: the screens of the app (5.7), so P7 is complete. `this_device` (6) is built, so every part of this document is |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.11 |
| Phases | P4 (question for reading), P5, P7 and P8 of [script_plans.md](script_plans.md) (PAI-ORCH-042) |
| Related | [script_compiler.md](script_compiler.md) (PAI-ORCH-044), [explore_then_act.md](explore_then_act.md) (PAI-ORCH-038, one question per folder), [scheduled_actions.md](../task_scheduler/scheduled_actions.md) (PAI-ORCH-010) |
| Implementation references | Existing: `tasks/manager.py` (`gate`, `apply_authorization`), `security/consent/`, `planning/explore.py` (`folder_of_look`), `skills/scheduled.py`, `scheduler/`. Built: `planning/script/places.py`, `tasks/reading.py`, `tasks/approval_groups.py`, `tasks/step_turn.py`, `tasks/answers.py`, `api/routes/approvals.py`. `planning/script/when.py`, `alone.py`, `scheduled.py`, `unattended.py`, `this_device.py`, `scheduler/scripts.py`. App: `ui/schedules/scheduled_script_view.dart`, `models/scheduled_script.dart`, `schedules/script_versions.dart`, `schedules/schedule_runs.dart` |

## 2. Problem Statement

- Reading 20 logs asks 20 times. Nobody reads the twentieth question, so 20 questions protect less than one good one.
- An action with a value from another step cannot run on a schedule, so "every morning, check the server and tell me" does not work.
- "This machine" means nothing to the planner except a name in a list.

## 3. Fixed Decisions

| # | Decision | Reason |
|---|---|---|
| G1 | A group is a way to **show and answer** several approvals at once. Each action keeps its own task, its own check and its own audit entry | No second gate. What the server allows stays decided where it is decided today |
| G2 | A question for reading names **places**; one for changing names **exact calls** | What is read is often known only while running; what is changed must be seen before |
| G3 | An answer is valid for one run of one plan and is never stored as a grant | D6 |
| G4 | Some actions are never in a group (4.4) | They ask alone today, for good reasons |
| G5 | No answer covers more than the user saw. Anything else asks again | - |
| G6 | A schedule runs a fixed, stored script without a model | Nobody is there to notice that a model changed its mind |

## 4. Grouped Approvals

### 4.1 The question for reading (P4)

Before the first step that would ask, code lists the places the script reads:

| Read | Place |
|---|---|
| A path written in the script, a folder constant, a listing and files it returned | The folder, on that device |
| Something without a path (`docker.logs`, `clipboard.read`) | The tool, on that device: "logs of containers on server" |

> **PAI wants to read** · server: `/data/pai/logs`, logs of containers · laptop: `/home/chethan/Documents` — [Allow] [Choose…] [No]

```python
class ReadPlace(BaseModel, frozen=True):
    device_id: str
    capability: str               # files.* counts as one
    folder: str | None = None     # None: the whole tool on this device
```

- Allowed places are kept in memory on the server, in the run's `ExecutionContext.read_places`. After a restart they are gone and PAI asks again.
- `TaskManager.apply_authorization` lets a call pass without a question only if: `effect_of` says `READS` (PAI-ORCH-044, 5.4), its static risk is below HIGH, it is not a bound capability, no admin policy asks each time, and **every path it has lies
  inside an allowed folder of that device** after `..` and `.` are resolved (`explore.folder_of_look`; folders that are too wide are refused as there).
- **Change of an existing rule:** today an untrusted value always asks again. File names from a listing are untrusted, so grouping would be useless. New: an untrusted value does not force a question if the parameter is a path,
  the path is in an allowed folder, and it passed "a listing on that device returned it" (PAI-ORCH-044, 6.2). For any other parameter the rule stays. This needs the security review of P4.
- A step that reads outside the places asks by itself.
- Declined place: its steps count as declined; the others run.

**Built (P4), and what differs from the above:**

| Design | Built | Why |
|---|---|---|
| Places in `ExecutionContext.read_places` | `tasks/reading.py` (`ReadingApprovals`, on the task manager), open only while one script runs (`of_script`). A step carries a random run id in its metadata | The gate has the task and not the context. An answer ends with its script, which is narrower than "the request" |
| Rule in `apply_authorization` | In `TaskManager._confirm_gate`, after refusals, the admin policy, pre-approval and remembered approvals | It can then only take the place of the user's answer, never of a refusal. Every covered read is audited (`consent_auto_approved`), the answer too (allowed and declined places) |
| A path written in the script: its folder | That file only | The user should not open a folder because one file in it is read |
| Untrusted paths only | Also "whether the step runs at all" (`condition`) | `if f.size > 0:` is decided by a listing, and would bring back one question per file. Nothing is read that the user did not allow |
| - | `condition` and paths are all: an untrusted search text, container name or anything else still asks by itself | As designed |
| Who asks | The first step that would ask; `ConfirmationInfo.places` lists everything. The other steps wait for that answer | One existing question with its stored state, instead of a second kind |
| Answer | `POST /tasks/{id}/confirm` with `places: [ids]` (the others are declined), `POST /tasks/{id}/deny` = none of them | - |
| Old clients | They show and approve the one step; the next step asks again. Their "no" declines all places | Nothing is allowed that was not shown; declining more is safe |
| - | A single step asks as before, with "this session" and "always" | Nothing to group |
| - | Folders too wide for one question (a whole home folder, `/etc`, `/var`), relative and `~` paths: the step asks by itself | `explore.is_wide` |

"For each" and "only if" in the plan view are in the titles of the steps (PAI-ORCH-044, section 5).

### 4.2 The question for changing (P5)

A task that needs approval waits inside its own run (`TaskManager._confirm_gate`: status `paused`, with its `confirmation`), so for the scheduler it is still running. The scheduler is told when a task starts to wait. As soon as **every** running step of the plan is waiting for approval, the waiting ones are put in one group:

> **PAI wants to change 3 things** · ☑ write `/data/pai/reports/health.md` on server (2.1 KB, show) · ☑ notify phone "2 errors" — **Hard to undo:** ☑ restart container `web-1` on server, only because total > 0

```python
class ApprovalGroup(BaseModel):
    id: str
    request_id: str
    user_id: str
    items: list[ApprovalItem]     # a view of tasks that wait right now
    status: ApprovalGroupStatus   # open | answered | expired


class ApprovalItem(BaseModel):
    task_id: str
    confirmation: ConfirmationInfo   # exactly what the single question shows today
    parameters_hash: str
    alone: bool                      # hard to undo, or reaches other people: its own line, never summed up
    only_if: str | None              # the condition, when untrusted text decided it
```

| Rule | Detail |
|---|---|
| Answer | `POST /api/v1/approvals/{group_id}` with `{approve: [task ids], decline: [task ids]}`. For each task the server does what `POST /tasks/{id}/confirm` or `/deny` does today, with scope `once`. That code moves out of the routes into one function used by both |
| Checked again | Owner, task still waiting, `parameters_hash` unchanged. A task that fails this is reported and not run |
| Not mentioned in the answer | Stays waiting; nothing is approved by leaving it out |
| `alone` | `effect_of` says `HARD_TO_UNDO`: deleting, moving, overwriting, stopping, reaching other people, and everything unknown |
| Later steps | A script whose later changes depend on earlier ones asks a second time, with what is known then |
| Old clients | They still see each waiting task and can answer one by one; both ways can be mixed |
| Voice, agents, schedules | No group: voice never approves, the other two have nobody to ask |
| Old single question | It is still sent at once for a task that waits alone in the plan; a group is only made for two or more. A client that knows groups hides the single questions of its items |
| Time limit | None today: a task waits until it is answered or cancelled. That stays |

The app (both looks) and the web chat get one dialog. The admin panel shows group and items in the trace.

**Built on 2027-01-01 (server side)**, with the switch of 4.1 (`orchestration.script_group_approvals`), for scripts and JSON plans. What is different from the text above, or was missing in it:

| Question | How it is |
|---|---|
| Steps on one device run in order, so they would never wait at the same time | A step that changes something **asks** as soon as its values are known, and **acts** when everything before it is over. Only when nothing but the order is missing: if an earlier step gives it a value, decides whether it runs, or has to have worked, it waits as before (`dag_scheduler._only_in_order`) |
| Waiting steps filled the four places of a plan | A step gives its places back while it waits, and takes them again afterwards (`tasks/step_turn.py`) |
| Rounds of a loop | All ask at once, and act one after another. "Over" means every round before it, because a declined one is over at once |
| Which field shows the condition | No `only_if`: the title of the step says it already ("Only if total > 0: Restarting web-1"), and `confirmation.untrusted_inputs` holds `condition` when untrusted text decided it |
| `parameters_hash` | Of the action, the device and the parameters |
| A question with places (4.1) | Never a line of a group; it has its own lines |
| At most 3 groups | Three *answered* groups per run. After that a new question that could be in a group fails with `too_many_questions`; what always asks alone still asks. Answering one by one does not count |
| A group when the user answers one of its steps by itself | The same group with one line less. It ends as `expired` when nobody waits for it |
| Order of the answer | Declined steps first, then the approved ones in the order of the question |
| After a reconnect | `GET /api/v1/approvals` lists the open groups of the caller |
| Notifications | The further rounds of one loop make no entry of their own |
| Trace | Span `approval.group` of the request: how long it was open, its lines, how it ended |

**Dialogs, built on 2027-01-01.** The web chat (`PAIDialogs.several`), the HUD look (a dialog) and the quiet look (a card in the conversation; both `approval_group_prompt.dart`) show the same:

| Question | How it is |
|---|---|
| What a line shows | The title of the step, then what really runs: capability, device and every value in full. Name and value are in two columns, so a value of several lines cannot look like another parameter |
| Order and buttons | "Hard to undo" first, then "Other changes". All are ticked. "No to all" has the focus; "Allow all 3" becomes "Allow selected (2)". An answer names every line: what is not ticked is declined |
| A click that was meant for the question before | "Allow" works after 0.6 seconds |
| Which question is on the screen | One at a time. It stays until it is answered; only a step that joins a group goes over to the group. Same rule in web (`questions`) and app (`OpenQuestions`) |
| A step is answered on another device | Its line goes, the other ticks stay. With no line left the question closes |
| The app was offline | `lookUp` reads the waiting tasks and `GET /approvals`. A server without that route: one question per step |
| The server did not take the answer for a step | It is asked about again if it still waits |
| Voice call and the pop-up over other apps | One question per step, as before |

Fixed on the way: when two steps waited at the same time, the app showed only the newest question and forgot the other until the next reconnect.

### 4.3 Loops that change something (P5)

- Every round is a task, so every round is a line in the group. More than `foreach_max_items` (20) rounds fail; the list is never cut.
- Rounds run one after another in the order of the script. If one is declined or fails, the others go on; what needs its result does not.
- `foreach_needs_confirmation` stays for JSON plans. A child of a script waits for its approval like any task.

**Built** on 2027-01-01 (`orchestration.script_changing_loops`, on by default since 2027-01-02 by the owner's decision, off before). With `script_group_approvals` all rounds ask at once (4.2); without it one after another. What the design above did not say:

PAI makes all calls of a step before the next step starts; Python takes turns. For a loop that only reads there is no difference. For one that changes something there can be:

| Script | Without a rule | Rule |
|---|---|---|
| `if server.df()[0].free_gb < 10: server.rm(f)` | Looks ten times first, then deletes everything | Planned as JSON. Every look in such a loop has to be at something of its own round (`script/loops.py`), on the same device |
| `server.cp(f, "/x"); server.cat("/x")` | Reads the last copy every time | Planned as JSON: a call after a change has to work on something of its own round |
| `server.cp(f, b); server.rm(f)`, one copy fails | Deletes the file that was not copied | The delete of that round does not run. After the loop, or in another loop, nothing of the delete runs while the copies have a gap |
| Two rounds turn out to use the same file | Another result than Python | `order_matters`: the step fails before its first call |
| Two such calls in a function of the script | Cannot be told from the text | Planned as JSON |

- **Limit:** `security.authorization.foreach_max_items` (20) rounds for a step that changes something, besides `script_max_calls` for all loops.
- **Going on with a plan** (resume, "try again"): a round that ran is joined and not repeated. It is found by what it asked for and not by its number, because a listing can be shorter the second time.
- `server.open(p, "w").write(text)` in a loop counted as depending on itself. Fixed in `script/sites.py`.
- Tests: `test_script_changing_loops.py` (600 random loops do what Python does, are planned as JSON, or stop with `order_matters`; each rule was switched off once to see the tests fail), `tests/consent/test_changing_loops.py` (the real gate, a declined round, a resumed plan).

### 4.4 Never in a group

`shell.exec`; keyboard, mouse and screen control; `process.kill`; everything of a plugin with "ask before each use"; a service's own question in the middle of a call. They ask alone.

### 4.5 Names from a result in bound actions (P5)

Today `transfer.send`, `docker.start|stop|restart` and `process.kill` take no value from another step at all. "Send the newest PDF to my phone" therefore needs a second planning stage.

| Capability | With scripts | Condition |
|---|---|---|
| `transfer.send` `path` | Allowed | A listing on the sending device returned it, or an earlier step wrote it. Asks every time, with the full path |
| `transfer.send` device | Never | Fixed in the script (D2) |
| `docker.*` `container` | Allowed | `docker.ps` of that device returned the name in this run. Its own line per container |
| `process.kill` `pid` | Never | A process number can belong to another program a second later |
| `shell.*`, `input.*`, `keyboard.*`, `computer.*`, `agent.*`, `watch.*`, `schedule.*` | Never | - |

The user approves the real value in the end, as when a second stage writes it. It still widens a security rule, so it is only built after its security review. Decided by the owner (section 8).

**Built on 2027-01-01** (`script/bound.py`, security review 7.3). It needs no switch of its own: it works for scripts only (the default since 2027-01-02). JSON plans keep the old rule.

| Question | How it is |
|---|---|
| Where it is checked | When the script is compiled, in the verifier, and with the real value just before the step starts (`ScriptRunner._check_bound`). One list says which parameters may do it (`refused_in_script`) |
| A file to send | Exactly a path that a listing of the **sending** device returned, that an earlier step wrote or copied to on that device, or a photo or screenshot made there. `folder + "/" + file.name` is fine when it gives that same path. `file.path + ".gz"` is not |
| A file made by a step that failed | Does not count; in a loop only the rounds that worked |
| A container | Exactly a name of `docker.ps` on the same device. `docker.stats` also gives names, but the decision says `docker.ps`. The model is told to choose by the statistics and take the name from the list (ISS-0538) |
| A value the script wrote itself, in a loop over written names | Allowed, as if it stood in the call |
| `dest` of `send` | Still has to be written down |
| Asks every time | The value is marked like text PAI read, so no approval from before covers it, also with `task_reference_taint` off |
| The file is not fetched first | `send` runs in PAI and not on the device. The usual mark "this file is on device X" is left out, or the file would be copied to PAI before it is sent |
| What the user sees when it does not fit | The step fails with `value_not_from_result`; nothing was sent or restarted |

## 5. Schedules (P7)

### 5.1 In the script

```python
@every("weekday 07:00")
def check():
    errors = server.grep_count("ERROR", "/data/pai/logs/app.log")
    if errors > 0:
        phone.notify("Server", f"{errors} errors")
```

| Form | Becomes |
|---|---|
| `@at("15:00")`, `"tomorrow 09:30"`, `"2027-01-05 09:30"`, `"in 10 minutes"`, `tz="Asia/Tokyo"` | One time |
| `@every("weekday 08:00")`, `"day 09:00"`, `"Monday 09:00"`, `"2 hours"` | Cron or interval |
| The function holds one call with known values | An ordinary schedule, exactly as today |
| Anything else | A **scheduled script** |

A scheduled function reads nothing from the script around it except constants. A value from a call outside is refused: "do it inside the function".

### 5.2 Storing and approving

As designed; what was built differs in a few points, listed in 5.6.

- The schedule row gets `capability = "script.run"` and `parameters = {"_script": ScheduledScript}`: text, hash, language version, compiled calls with devices. As with skills, what the user approves
  **is** the stored content: another hash ends the standing approval.
- `script.run` cannot be planned, called by an agent or sent through the API. Only the compiler makes it.
- Checked when it is made and again before each run, for every call, through `ScheduleValidator.preflight` with the known values.

| Parameter of a call | Known | From trusted results | From untrusted results |
|---|---|---|---|
| Path, device, recipient, container, any other | Yes | No | No |
| Text in `CONTENT_PARAMETERS`, and title and message of a notification | Yes | Yes | Yes, shown in the approval as "text from `app.log`" |
| Path that is only **read** | Yes | From a listing of an approved folder | The same (section 8) |

- Refused completely: bound capabilities, everything that asks each time, outward and destructive service tools, `ask`, `more`, more than 20 calls.
- **Writing data of one device to another is refused, whatever call does it.** The compiler knows from "reads" (PAI-ORCH-044, 5.1) which devices a value came from. A note or a summary made by PAI from the data counts as data
  of that device. A notification to a phone is allowed: its text is shown to the user, in the approval too.

### 5.3 Running

1. The scheduler finds the due row, as today, and checks the script's hash, approval, devices and each call.
2. It runs the stored calls with `DAGScheduler.execute` and a `ScriptRunner`, origin `SCHEDULED`. No model, no planner, no repair, no replan.
3. The standing approval counts for a call only if its known parameters are the approved ones and every tainted parameter is one the table allows. Otherwise the call fails. It never waits for an answer.
4. A run that is still going when the next is due: the next one is skipped, as today.
5. The end is told as for a scheduled skill: fixed text. Printed text is kept in the run's history and never pushed, because it can hold somebody else's words.

### 5.4 Changing it

A schedule is changed by asking for a new one. The approval then shows both versions line by line. The Schedules screen shows the steps in words, next runs, last result, and the script under "details".

### 5.5 Built: one fixed call (P7, part 1)

Built on 2027-01-02: `script/when.py` (times), `script/alone.py` (takes the function out of its script), `script/compile.py` (`_schedule_task`), `script/planner.py` (what the model is told), prompt `planning/script` v1.5.0.
It needs no switch of its own: what comes out is a `schedule.create` step like the one a JSON plan has, with the same validation, approval and screens.

- **P7 has three parts:** this one; scheduled scripts (5.2 to 5.4, `orchestration.script_schedules`); the Schedules screens.
- **The function becomes a script of its own:** the imports, the fixed values and functions it uses, its body, and a call of it. That script is checked and compiled like any other. If it has exactly one call, runs once, needs no
  result, does not read the clock and prints nothing that needs a result, the call is scheduled. Everything else is planned as JSON until part 2.
- **The step** has the id of the line with `@at` / `@every`. It keeps its place among the other steps, so "delete the old reminder, make a new one" stays in order, and it may stand under a condition. In a loop: JSON.
- **`notify`** becomes the plain reminder (title and text, no approval). `phone.notify` goes to that phone; `notify` without a device to whichever device is online then. Any other call is stored with its device and its parameters.

| Form | Becomes |
|---|---|
| `"15:00"` | The next time it is 15:00 in the time zone |
| `"today 15:00"`, `"tomorrow 15:00"`, `"Friday 15:00"`, `"2027-01-05 15:00"`, a `datetime` worked out from the clock | That moment. Over for more than 2 minutes: the model is told, with the time it is now |
| `"in 10 minutes"` (hours, days) | `after_seconds`, counted from when the schedule is made |
| `"weekday 08:00"`, `"weekend ..."`, `"day ..."`, `"Monday, Friday ..."` | Cron |
| `"2 hours"` (minutes, days) | Interval |

What goes back to the model as a mistake:

| Mistake | Why |
|---|---|
| The function uses a value from a call, from the clock, or one that is set more than once or changed later | It would have another value by then. Said with the name and "get or work it out inside" |
| It puts something in a list or dict from outside | Nothing is kept from one run to the next |
| `ask` or `more` inside it; a call that makes, changes or deletes schedules or tasks | Nobody is there to answer; a schedule must not make more of itself |
| The goal wants something later ("remind me at 21:45") and the script notifies now | Said once. In the live check the model did this in 22 of 24 runs of three goals |
| A repetition the goal does not name; "tomorrow" in the goal and another day in the script | The checks of JSON plans (`schedule_note`), said once |

- **The reply.** An action that needs approval does not run until the user approves it in the Reminders screen. The script cannot know that, so its printed text is then only material: the model writes the reply and sees the result
  of the step, which says so.
- **Live check, local model:** 13 goals for later, 8 runs each, measured twice with the final wording: 103 and 104 of 104 become the right schedule. Before the new prompt and the check for "now": 73 of 104, and 8 more made two
  correct schedules instead of one. A goal for now ("send a notification to my phone that says dinner is ready") was done at once in all its runs. `tests/planning/live/test_script_schedules_live.py` has eight of the goals.
- **Limits.** A `print` with fixed text inside the function says nothing to anybody. A schedule made in a loop is JSON, and so is everything that works something out while `orchestration.script_schedules` is off.

### 5.6 Built: scripts on a schedule (P7, part 2)

Built on 2027-01-02, behind `orchestration.script_schedules` (on by default since the same day, PAI-ORCH-046, 4.8; reloadable; prompt `planning/script` v1.6.0). A function that does more than one fixed call is stored as a script, approved once and run without a model.

| Part | Where |
|---|---|
| What may run with nobody there | `planning/script/unattended.py` (`check_unattended`), called by `compile.py` (`_script_that_runs`) |
| What is stored | `planning/script/scheduled.py` (`ScheduledScript`: the script record and its compiled steps) |
| Checking it when it is made and before each run; running it | `scheduler/scripts.py` (`ScheduledScripts`), wired in `app_context.py` |
| Due times, one run at a time, time limit, history, telling the user | `scheduler/scheduler_service.py` (`_run_script`, `_show`, `_tell_ended`) |
| A step that would have to ask fails | `tasks/manager.py` (`NEVER_ASKS_KEY`) |

**How the script gets there.** The step is an ordinary `schedule.create` with `capability: script.run`. Its parameters hold only the hash. The script itself is in the metadata of the task, where no model, agent or request can write;
the handler compares the two. The API refuses `script.run`, and refuses to change what such a schedule does ("asking for a new one"). Its time, title and on/off can be changed.

**The clock.** `datetime.now()` in the function has no value when the schedule is made, so nobody mistakes the day of making for the day of running. Each run puts its own time in. A path with the date in it is the script's own
text, not a result, and is allowed.

**Where the built version differs from 5.2 and 5.3**

| Designed | Built | Why |
|---|---|---|
| The table tells trusted from untrusted results | A result is a result. Text may come from any, everything else from none, except a path that is only read | The user approves before any result exists. One rule is easier to check and to tell the model |
| A text from a result is shown in the approval as "text from `app.log`" | Each step names the steps whose results it uses, and shows what it works out as the script writes it (5.7) | It is exact for every step, also where a text comes from several results |
| Approval is decided by each call alone | A script also needs approval when one of its calls is not fully known beforehand, even if that call alone would not ask | "What it does depends on what it finds" is for the user to accept |
| The end is told as for a skill | Only when it failed, or when it printed something. A run that found nothing says nothing | The script notifies the user itself. "Finished" every morning would be noise |
| Printed text is kept in the history | The last one is kept, at most 4000 characters, in `schedules.last_run_said` | A schedule has no list of runs |

**A run**

1. Every device the script works on has to be connected, else the rules for a missed run apply. A device that only shows a notification need not be: the notification goes the way of a reminder and is pushed to a phone that is away.
   `notify` without a device goes to a phone before a computer, and never to a server.
2. Every call is checked as far as it is known: the tool is there, the values fit, and the authorization allows it. A file whose path is known only later (one of a listing, or a dated one behind a condition) is checked when the
   step starts.
3. The steps run with the approval of the schedule. They carry no mark for values from results: the approval covers what the table allows. What it does not cover fails with "nobody is there to give it".
4. A run that is still going when the next is due: the next is skipped. After 30 minutes a run is ended. Summaries count as the user's usage.
5. Turning the switch off stops the scripts that are on a schedule already. They say so in their history.

**What goes back to the model as a mistake**

| Mistake | Told |
|---|---|
| A path that is changed, a recipient, a title or another value from a result | "the user approves it before it runs. Write the value itself" |
| Writing on one device what came from another, also through a summary or a note | "Notify the user instead, or save it as a note" |
| A tool that needs the approval every time (`docker.restart`, `shell.exec`, `process.kill`) | "Leave it out and notify the user instead" |
| More than 20 calls; a function that calls nothing | The limit; "nobody sees what it prints: notify the user" |
| `@every("22:10")` or `@at("weekday 08:00")` | Both right forms: once, and again and again |
| `server.root / "name"` | Paths are text and are joined in an f-string |

**Live check, local model, 8 runs each.** 5 goals that work something out (errors of a log, a full disk, a summary of logs, a copy with the date in its name, a container that stopped) and 16 that do not: all 168 became the right
schedule. Three things had to be changed for that:

| Seen | Cause | Change |
|---|---|---|
| "Every morning at 8" became weekdays only, 8 of 8, also with v1.5.0 | The first example of `@every` was `"weekday 08:00"` | It is `"day 08:00"` |
| "Set a reminder for 22:10" failed 8 of 8 | `@every("22:10")`, and an error text that spoke of work for now | The text names both right forms |
| The dated copy lost its date, or failed on `/` | The prompt asked to write out every path; `/` was only a `TypeError` | "With the date in it where the goal wants one"; a check before the script is compiled |

**Limits**

- A call behind a condition on a result, whose path holds the date, is not checked for its folder until it runs. It then fails and the user is told.
- Nothing is remembered from one run to the next, so "tell me when it changed since yesterday" is not possible, unless the script saves it in a file itself.
- Loops keep the limits of 4.3: a loop whose calls would have to take turns is planned as JSON, which cannot do such work on a schedule.

### 5.7 Built: the screens (P7, part 3)

Built on 2027-01-02 in the app, in both looks, on a phone and on a desktop. The web has no page for schedules, so there is nothing to change there.

**What the API gives.** `parameters` of a schedule with `script.run` is `{"steps": [...], "script": text}` (`ShownScript` in `planning/script/scheduled.py`). It is made from the stored script, so it is what is approved.

| Field of a step | Meaning |
|---|---|
| `title` | The step in words, with "For each ..." and "Only if ..." |
| `device` | The device id; `self` for what PAI does itself; empty for a notification that goes wherever the user is then |
| `open` | The values each run works out, by parameter, as the script writes them: `{"path": "f'/data/pai/{day}.md'"}`. The title can only say "Writing …" |
| `uses` | The numbers of the steps whose results it uses |

**What the screens show**

| Screen | Shows |
|---|---|
| Approval | The steps with their devices, the script itself (open from the start: the approval is for exactly this text), when it runs, the risk |
| Approval of a new version | The two scripts line by line instead, with the whole one behind a button. If the earlier one is still on, the dialog says so, because both would run |
| List, and the pane beside it | "Script", all its devices by name, the steps, what the last run printed |
| History | The same, and the runs. A run with several steps opens in place and lists them; each opens its task |
| Editor | Title, times and the rule for missed runs can be changed, and the approval stays. What it does is only shown, with "ask PAI for a new one". The app sends no action, parameters or device |

- **Which one is the earlier version.** Nothing says which schedule a new one replaces. The app takes an older script with the same title, or with at least half of the lines in common, and of several the one with the most.
  When the old one was deleted before, there is nothing to compare with, and the whole script is shown.
- **Runs, not steps.** Every task of a run carries the same `schedule_run` in its metadata. Before, a skill on a schedule with three steps counted as three runs (ISS-0526). A run counts as failed when one of its steps failed,
  also where the script had an answer to that (`try`). The state on the list ("Ran OK") knows better: it is the one of the whole script.
- **What a run printed** is shown as plain text, never as Markdown or as a link. It can quote a file.
- **Tests:** `frontend/test/schedules/script_schedule_test.dart` (every screen in both looks, light and dark, phone and desktop), `tests/planning/script/test_script_unattended.py`, `tests/scheduler/test_scheduled_scripts.py`.
  Twelve rules of the app were switched off one at a time; a test failed each time.
- **Limits.** The approval shows a custom time as "Cron: 0 7 * * 1-5", as for any other schedule. A script of more than 600 lines is not compared.

## 6. `this_device` (P8)

Built on 2027-01-02: `planning/script/this_device.py`, prompt `planning/script` v1.7.0. It has no switch of its own: it works wherever scripts do (`orchestration.plan_language: script`).

`this_device` in a script is the device the request came from (`X-PAI-Device-Id`, the `device_id` of a chat or voice request).

| Situation | What happens |
|---|---|
| Known device | The word is replaced with the name of the real device before anything else looks at the script. Every later check, the stored script and the approval see the real one |
| Request from the web without a device | PAI asks which device, with the online ones as options |
| The device cannot do it | PAI says so and offers the devices that can. It never moves the step by itself |
| The device is not connected (it can still send a request) | PAI says so and offers the others |
| The words do not fit: "this laptop", said on a phone | PAI asks, with the devices of that kind first |
| In a schedule | The real device at the moment the schedule is made; the approval shows its name |
| Voice | The device the user speaks to |

The model writes `this_device` only when the goal says "this", "here" or the like. "My laptop" is `laptop`, and "near here" is a place.

### 6.1 Which name the model wrote does not matter

A model that reads "the containers on this phone" and knows that only the server has containers may write `server.docker.ps()` at once. So code looks at the words of the goal as well: "this phone", "this work laptop", "this device", but not "this phone number" or "this desktop app".

| The script | What happens |
|---|---|
| Uses a device the goal names in another way ("from my server to this phone") | Accepted |
| Uses only other devices, and the device of the request has none of the tools | The question "cannot do it" |
| Uses only other devices, and the device of the request could do it | The model is told once; if it stays with it, PAI asks which device is meant |
| Uses no device ("what does this laptop cost?") | Accepted, nobody is asked |
| "This laptop" after a conversation about "my laptop", said on a phone | The one that was talked about |
| "This server" | Accepted: nobody holds a server, so it is the one that was talked about |

The question is made by code and is the whole plan (`chat.ask`, `metadata.asked`, also on the trace spans `planner.script` and `planner.script_plan`). The model is not asked for a way around it. The answer is an ordinary next message, understood with the conversation.

### 6.2 Limits

- The words of a goal are known in English only. In another language the word `this_device` still works. When the device is then unknown or cannot do it, the model is told once that the goal does not say "this device"; if it stays with it, PAI asks.
- JSON plans do not know the word. They go on as before.
- "Remind me on this phone" written with plain `notify(...)` goes to wherever the user is when it runs, as any reminder does.

### 6.3 Tests

`tests/planning/script/test_script_this_device.py`: every row above, whole plans, schedules, a step of a skill. Each rule was switched off once, and a test failed each time.

Live goals (`tests/planning/live/test_script_this_device_live.py`, local Qwen3-32B-AWQ): 10 for work on the prompt, 4 held out.

| Goals | Result |
|---|---|
| The first 8 | 48 of 48 |
| 2 added later (a file from this phone, a screenshot of this laptop) | 32 of 32 |
| 4 held out, first run | 19 of 24. 5 misses were one goal, a screenshot that is described: ISS-0528, not caused by `this_device` |
| 4 held out, after ISS-0528 was fixed with goals of our own | 22 of 24 |
| The 54 older goals (dev), one run each | 48, as with the prompt before (48 to 51) |

## 7. Security, Phases and Tests

| Risk | Rule | Test |
|---|---|---|
| A group approves something the user did not see | G1, `parameters_hash`, answer by task id | Changed parameters after the question; id of another request, of another user |
| "Allow reading `/data`" opens `/data/../etc` | Path resolved before the comparison; the device checks links and its folder rules itself | `..`, `//`, a link out of the folder |
| A file name chosen by somebody else leads to a harmful read | Only inside allowed folders, only exact names from the listing | Name with `/`, with `..`, with a line break |
| Many harmless lines hide a harmful one | `alone` items first, own lines, never "and 5 more" | 20 items with one delete |
| Approval fatigue comes back as many small groups | At most 3 groups for changing per run; then the rest fails with a plain message | Yes |
| A schedule sends data away | 5.2 | Every way: `send`, `open(..., "w")`, clipboard, note, service |
| A schedule is changed after approval | Hash over text and compiled calls | Yes |
| A person at a web page without a device gets "this device" wrong | Asks, whichever device the model wrote (6.1) | Yes |

| Phase | Work items | Done when |
|---|---|---|
| P4 (part) | `script/places.py`; `read_places` in the context; the rule in `apply_authorization`; question in app, web | A loop over 12 logs shows one question; every row above about reading is tested; security review closed |
| P5 | `tasks/approval_groups.py`, route, events `approval.group`, dialog in app (both looks) and web; loops that change; 4.5 | Unticking one item stops only what needs it; old app version still works against the new server |
| P7 | `script/scheduled.py`, `script.run` in validator and scheduler, Schedules screens | The weekday health check runs in a test with a moved clock, without a model, and each refused case is refused when it is made |
| P8 | Compiler, planner question, prompt line, about 12 new goals (4 held out) | Each row of section 6 is tested |

### 7.1 Security review of the question for reading (2027-01-01)

Attacker: text in a file, file name or web page that reaches the model or a value. Goal: read something the user did not allow.

| Checked | Result |
|---|---|
| Path tricks: `..`, `.`, `//`, a folder that only begins alike, relative, `~`, line break in a name | Compared after normalising; anything code cannot judge is not covered and asks (`test_script_places.py`) |
| A listed name that leads out of its folder | Refused before the gate (`host._path_in`, PAI-ORCH-044, 6.2) |
| Another device, another script, another user, a stored or made-up mark | Not covered: device in the place, random run id, user compared (`test_reading_question.py`) |
| Changing, HIGH risk, bound tools, "ask before each use" | Never covered; checked from the static tables and again from the risk the question itself shows |
| A path that disguises the dialog (hidden or direction characters, line breaks) | Shown as `?`; clients write it as text |
| The answer: unknown ids, longer than this run, sent twice, after a restart | 422, 422, 409, and after a restart only the one step or nothing |
| A step that is interrupted while it asks | The question closes, the others ask again; nobody waits for ever |
| The device moves the step to another device after the answer | Not possible: a step of a script names its device |

**Accepted limits:** a link inside an allowed folder can lead to another folder that the owner opened for PAI on that device; the files plugin resolves links and never leaves those folders, and PAI cannot see the target beforehand. Exploring has
the same limit (PAI-ORCH-038, 5.9). What is read goes to the model that writes the reply, as with any approved read.

### 7.2 Security review of the question for several steps (2027-01-01)

| Checked | Result |
|---|---|
| A step that the user did not see is approved | An answer names task ids; an id that is not in the group refuses the whole answer (422) and nothing was answered |
| The action changes after the question | Action, device and parameters are compared by hash when the answer comes; a step that differs stays waiting (`not_answered`) |
| Another user, or a device credential | Another user gets 404, the same as for an unknown id; device credentials may not use `/approvals` (`test_device_enrollment.py`) |
| Two answers at the same time | The second gets 409 or 404 |
| More than "this run" through a group | Not possible: the body has no scope, each step is confirmed with `once` |
| Commands, keyboard and mouse, looking at the screen, ending a process, "ask before each use", a service's own question | Never in a group |
| A made-up mark in a stored plan | Opens nothing: the run id is random and known only in memory, and the user is compared |
| Time between approval and action | The step is authorized again after it waited for its turn, so access that was taken away meanwhile counts |
| A group that stays open for ever | It ends with its plan; `expired` is sent to the clients |
| Voice, agents, schedules | No group (`test_when_a_script_asks_once_for_several_steps`) |
| The dialog hides or disguises something | The title comes from the plan, so the capability, the device and all values stand below it, as plain text. Content that PAI read is marked on its line |
| A question appears under the finger | "Allow" is off for the first 0.6 seconds; "No to all" has the focus |

Each rule was switched off once in a copy, and a test failed each time.

**Accepted limit:** a step can be approved before an earlier one ended that it does not need. If that one fails, the approved step still runs, as it did before; the user just could not see the failure first.

### 7.3 Security review of names from a result (2027-01-01)

Attacker: whoever can put text, a file name or a container name on a device. Goal: make PAI send another file, or stop another container, than the user wants.

| Checked | Result |
|---|---|
| A path or name out of a text (a web page, a log, a model's answer) | Refused when compiled, and again at the start: only exact names of a listing, `docker.ps` or an earlier step count |
| A real name put together with something else, cut or replaced | Refused; the whole value is compared |
| A listing or a container of another device | Refused; the device of the result is compared |
| `..` in a path, a listed name that leads out of its folder | Refused (`_written_out`, `host._path_in`) |
| An approval "for this session" for the same container or file | Does not cover it (`test_script_bound_values_ask.py`) |
| Where it goes, the process to end, commands, keyboard and mouse | Never from a result |
| A stored plan that was changed to another action | Stopped by the verifier and again before the step starts |
| Many at once | Each is one line of a group, under "Hard to undo" when it is, and at most `foreach_max_items` rounds |

Each rule was switched off once in a copy, and a test failed each time.

**Accepted limit:** a file name can be chosen to look harmless. The user reads the full path and the marking "came from something PAI read", and decides.

### 7.4 Security review of scripts on a schedule (2027-01-02)

Attacker: whoever can put text, a file or a page where the script reads it, and a model that wants more than it was asked. Goal: make a run that nobody watches change, send or read something the user did not approve.

| Checked | Result |
|---|---|
| A path to write, move or delete, a recipient, a query for the web, out of a result | Refused when it is made |
| Data of one device written on another, directly, through a summary, through a note | Refused when it is made |
| A file from a listing | Only read, only an exact name of that listing, and the folder is checked before the step starts |
| A model, an agent or a request schedules a script of its own | Refused: the script comes only from the compiler, and its hash has to fit |
| Another schedule is turned into a script, or the script's device or content is changed | Refused by the API |
| The stored script, its steps or its language version are changed in the database | The approval ends, or the script is refused ("ask for it again") |
| A device that was removed, a plugin that was switched off, a folder taken away, "ask before each use" set by an admin | Checked before each run |
| A step needs more than was approved | It fails at the gate. Nothing waits, and nothing is asked at night |
| What a file or page says reaches a notification about the run | No: that text is fixed. What the script printed is only in the history |
| One run on top of another, or one without an end | The next is skipped; a run ends after 30 minutes |

Each rule was switched off once in a copy, and a test failed each time.

**Accepted limit:** a notification of the script can hold words of a file ("3 errors: ..."). That is what the user asked for, and it goes only to the user's own devices.

Each is its own pull request with its own switch: `orchestration.script_group_approvals`, `script_changing_loops`, `script_schedules`, all off at first.

## 8. Decisions (by the owner, 2026-12-31)

| Question | Decision |
|---|---|
| May `transfer.send` and `docker.*` take a name from a listing (4.5)? | Yes, with the conditions there. It is stricter than what a second planning stage allows today, where the model copies the name by hand |
| May a schedule read a file whose name comes from a listing of an approved folder? | Yes, reading only. Without it "check the newest log every day" is impossible. D7 says that a path never comes from untrusted data, so this is an exception the owner agreed to |
| Should grouping also be offered for JSON plans? | The question for changing: yes, it only shows waiting tasks. The one for reading: no, places are worked out from the script |

## 9. Change History

| Version | Date | Change |
|---|---|---|
| 1.12 | 2027-01-02 | One question for several steps and for reading is on by default (owner, from real use: two of three questions were only in Activity). The app's Activity dialogs close when a question is answered elsewhere |
| 1.11 | 2027-01-02 | Scripts on a schedule are on by default (PAI-ORCH-046, 4.8) |
| 1.10 | 2027-01-02 | Loops that change something are on by default (PAI-ORCH-046, 4.7) |
| 1.9 | 2027-01-02 | P8: `this_device` (6). New against the design: the words of the goal count as well, whichever device the model wrote (6.1), and a device that is not connected |
| 1.8 | 2027-01-02 | P7, part 3: the screens (5.7). P7 is complete |
| 1.7 | 2027-01-02 | P7, part 2: a whole script on a schedule (5.6), security review 7.4. The first example of `@every` in the prompt is a day, no longer a weekday |
| 1.6 | 2027-01-02 | P7, part 1: a scheduled function with one fixed call becomes an ordinary schedule (5.5) |
| 1.5 | 2027-01-01 | Names from a result in bound actions (4.5) built; security review 7.3. P5 is complete |
| 1.4 | 2027-01-01 | The dialogs for several steps in the web chat and the app (4.2) |
| 1.3 | 2027-01-01 | P5, part 2: the server side of one question for several steps (4.2); security review 7.2 |
| 1.2 | 2027-01-01 | P5, part 1: loops that change something (4.3) built, with rules for calls that would have to take turns |
| 1.1 | 2027-01-01 | 4.1 built; the differences are in its table, the security review is 7.1 |
| 1.0 | 2026-12-31 | First detailed design, split from PAI-ORCH-042. A group confirms existing tasks one by one instead of keeping a list of allowed calls |
