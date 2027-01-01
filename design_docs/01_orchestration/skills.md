# Skills (processes and guidance the user teaches PAI)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-023 |
| Title | Skills: step-by-step processes PAI runs in order, and guidance the planner is offered |
| Module | [01 Orchestration](README.md) |
| Status | Accepted |
| Implementation status | Phase 1 built (2026-12-22): procedures, `/skills`, `/run`, two built-in skills, the app's Skills tab, run form and live checklist; off by default (`skills.enabled`). Phase 2 built (2026-12-23): PAI writes a skill on request, the app editor, "Save as skill", start phrases, checkpoints. Section 9 has the rest. Phase 3 built (2026-12-23): guides in the planner and agent prompts, "which skill fits?", own copies of built-in skills. Phase 4 built (2026-12-23): skills on a schedule, use and failure counts, the admin page, the web Skills list and checklist |
| Created / Updated | 2026-12-13 / 2027-01-02 |
| Version | 0.11 |
| Related | [dag_planner/staged_planning.md](dag_planner/staged_planning.md) (PAI-ORCH-018), [dag_planner/plan_checks.md](dag_planner/plan_checks.md) (PAI-ORCH-017), [dag_planner/task_references_design.md](dag_planner/task_references_design.md) (taint), [capability_routing.md](capability_routing.md) (capability retrieval is the model for skill selection), [dag_planner/planning_strategies.md](dag_planner/planning_strategies.md) (the `hierarchical` run executes a procedure), [integrations_mcp.md](../02_plugin_system/integrations_mcp.md) (PAI-PLG-019: the services skills use), [routines plan](../11_agents_and_automation/routines_handoff_integrations_plan.md) (PAI-AGT-006 Part A, replaced by procedures) |
| Implementation references | `src/pai/skills/` (README there), `src/pai/api/routes/skills.py`, `src/pai/storage/repositories/skill.py`, `src/pai/config/models/skills.py`, `skills/` (built-in skills), `src/pai/planning/strategies/hierarchical.py` (the engine and its hooks), `tests/skills/`. `frontend/lib/skills/`, `frontend/lib/ui/skills/`, `frontend/test/skills/` |

## 2. Problem Statement

The planner invents every decomposition from scratch from the goal and the capability list. People have routines they want done their own way ("my weekly report: list the newest files in `~/reports`, summarize, email Dana"), and PAI has recurring good practice of its own (how to research with web search, how to read a log safely). Today the only places such knowledge can live are the prompt (changed by a developer and a release) and procedural memory (`KNOWN PROCEDURE` lines learned from past runs, not editable by the user).

A **skill** is a short, named, human-written document. There are two kinds:

- a **procedure** has numbered steps. PAI runs exactly those steps, in that order, shows progress per step and stops when one fails. This is what "do this process step by step" needs;
- a **guide** has no steps. It is advice offered to the planner when it fits the goal.

PAI ships some (built-in), an admin may add shared ones, and a user may copy and change a built-in or write their own.

Version 0.1 of this design had guides only. Advice is not enough for a process: the planner may ignore, merge or reorder it.

## 3. Goals and Non-Goals

### Goals
- A procedure runs its steps in order: none skipped, reworded or added by a model. The user can watch, pause at a checkpoint, continue and cancel.
- A step may use any capability the user has: devices, files, notes and connected services (Gmail, Calendar, GitHub ...).
- Creating one is easy: a form, "save this run as a skill", or describing it in chat.
- Built-in skills shipped with PAI, reviewed like code (files in the repository).
- A user can **fork** a built-in (their own editable copy that remembers its parent and version), or create a skill from nothing. Editing never changes the built-in.
- Skills are selected per request (a few at most, bounded in size) and shown to the planner and the agent as data, never as authority.
- Authors get fast feedback: linting on save, a "which skills match this sentence?" dry run, and trace output saying which skills were offered and how the plans that used them ended.

### Non-Goals
- Skills never add or remove capabilities, change a risk level, skip a confirmation, choose a device the user does not own, or carry user data or secrets. Every plan that mentions a skill is still verified, authorized, confirmed and tainted exactly as before.
- No import from a URL or a registry in the first version (untrusted text; see 8).
- No branches, loops or variables beyond 5.3 (`foreach` covers "for each item"). A skill is a checklist, not a programming language.
- Nothing a model, a tool or a web page wrote becomes a skill by itself: a draft is stored only when the user reviews and saves it.

## 4. Alternatives Considered

| Option | Why not (first) |
|---|---|
| Put every routine in the planner prompt | Needs a release per change; every user pays the tokens for every routine |
| Reuse procedural memory (`KNOWN PROCEDURE`) | Learned, not authored; the user cannot read, edit or fork it; guarded writes (`MemoryGuard`) deliberately keep model text out |
| HTN methods (structured, deterministic) | Needs a method library and an authoring story; an ordered list of steps covers the need |
| A separate `Routine` model (PAI-AGT-006 Part A) | A second store, editor and runner for the same idea; a procedure whose steps are all fixed calls **is** a routine |
| Hand the whole process to a ReAct agent | The model chooses the next action each turn, so order and completeness are not guaranteed |
| Skills as MCP prompts | They would be written by the server, not the user |
| Database-only built-ins | No review or history for free; files in the repo give both |

## 5. Proposed Design

### 5.1 Layers, forks and versions
- **Built-in**: files `skills/<id>/SKILL.md` in the repository, read-only at run time, versioned by the file's `version` field and git history. Loaded at startup; a frozen cache like the prompt registry.
- **Admin-shared** (later): rows owned by the system, visible to all users, editable only by an admin, audited.
- **User**: rows owned by one user. Created from nothing, or by **forking** a built-in or shared skill: the copy stores `forked_from` (skill id) and `forked_from_version`.
- **Precedence** when two skills match the same request: the user's fork beats the skill it came from; otherwise higher selector score wins. "Reset to default" deletes the fork.
- **Upstream updates:** when a built-in's version is newer than a fork's `forked_from_version`, show a diff and an "update my copy" action. A fork is never overwritten silently.
- Every edit of a user skill appends a row to `skill_versions` (bounded, for history and diff).

### 5.2 File format
A folder with `SKILL.md` and, for a procedure, `steps.yaml`. `SKILL.md` uses the header of the open Agent Skills format (`name`,
`description`), so guides written for other tools can be read later; PAI's own fields sit beside it. (To check against that
format's specification when building the loader.) User skills hold the same two parts in database columns.

```
--- SKILL.md
name: weekly-report
description: Prepares my weekly report. Use when I ask for my weekly report or a summary of this week.
version: 1
triggers: ["weekly report", "prepare my weekly report"]
requires: [calendar, github, gmail]          # connectors or plugins; "needs Gmail" when one is missing
parameters:
  - {name: recipient, description: who gets the draft, required: true}
  - {name: days, description: how many days back, default: 7}
---
Keep it under one page. Group by project. Never include private events.
```
```
--- steps.yaml
steps:
  - id: events
    do: calendar.list_events                 # fixed step: this capability, these parameters
    with: {start: "{{ today - days }}", end: "{{ today }}"}
  - id: work
    say: Find the issues and pull requests I closed in the last {{ days }} days      # worded step
  - id: report
    say: Write the report from the events and the closed work
    checkpoint: Does this report look right?     # stop and show it to me first
  - id: draft
    say: Create a Gmail draft to {{ recipient }} with the report
```

| Step field | Meaning |
|---|---|
| `say` | A step in words. The planner turns this one step into tasks when it is its turn |
| `do` + `with` | A fixed call. No model is used, and `say` beside it is only the label in the checklist. `with` takes literals, `{{ parameter }}` or a `$ref` to an earlier fixed step |
| `after` | Steps it waits for. Default: the previous one, so a plain list is strictly in order. `after: []` lets steps run side by side |
| `on_failure` | `stop` (default) or `continue`: the run goes on, except for steps that read this step's result with a `$ref`. Steps that only come later still run |
| `checkpoint` | Pause after the step, show the result, ask to continue |
| `expects` | What the result should be, in words (shown to the planner) |

`{{ }}` takes a declared parameter, `today`, `now`, or a date plus or minus a number of days. Nothing else: no expressions, no
template engine, filled by code. Limits: 20 steps (today's `hierarchical_max_steps` default is 10, maximum 20), one page of guidance.

### 5.3 Running a procedure
PAI already has the engine. The `hierarchical` strategy (`HierarchicalRun`, `HierarchicalFlow`) plans one outline step at a time, runs
it through `_execute_plan` with every gate, passes results on as bounded data with taint, keeps budgets, and can resume from
the plan record. A procedure is that run with **the user's steps as the outline**:

1. `SkillRunner` checks what the skill needs. Missing connector or device: say so with a Connect button, run nothing.
2. Parameters come from the message or the run form; a missing required one is asked **before** step 1.
3. The steps become an `Outline`; the outline model call is skipped (`SkillRun`, a `HierarchicalRun` whose steps are given), and the
   three-step minimum (a rule for model-written outlines) does not apply.
4. Worded steps are expanded one at a time by the planner, with the guidance text and earlier results as data. Fixed steps skip the
   planner but **not** the verifier. A skill of fixed steps only makes no planning call at all.
5. `hierarchical_revise` is off for procedures: a model may not reword, drop or add the user's steps.
6. A worded step whose own call was wrong is planned once more (existing behaviour); a fixed step is not, since the same call would fail again. A denial, timeout or lost device stops the run
   (or that step, with `on_failure: continue`) and is never worked around.
7. At a checkpoint the run is saved as `waiting` and its result shown. "Continue" is a new request that starts from the saved record; "change it: ..."
   repeats that step once with the note; "stop" ends it. A wait ends after `skills.checkpoint_timeout_hours` (24).
8. One reply at the end: what each step did, and what did not run.

This works whatever `orchestration.planning_strategy` is set to: the strategy is pinned for the run, as resume does today.

**Starting one:** the Run button, `/run weekly-report recipient=dana@example.com`, or a message that matches a trigger phrase (exact after
normalising case and punctuation; `FastRouter` must send these to ACT). A looser match never starts a run by itself: PAI offers it
("Run *Weekly report*?") because running the wrong process is worse than asking.

**Approvals** are decided at run time per action, exactly as in chat. Running a skill approves nothing. A tool that sends, shares or
deletes asks every time. An "approve the whole skill" button is deliberately absent.

**Schedules:** only a procedure of fixed steps, no checkpoint, and every step passing `ScheduleValidator.preflight` can be scheduled. Worded steps
cannot be checked in advance, so they are not schedulable in this version. The editor says which step prevents it.

### 5.4 Selecting guides (what the planner is shown)
Procedures are never pasted into the planner prompt; this section is about guides.
1. Candidates: the user's enabled skills, plus built-ins and shared skills they have not turned off.
2. Rank by keyword and trigger match first; a small model call only when keywords are not confident (same `hybrid` idea as capability retrieval, `planning/capability_select.py`). Skills whose `requires` are unavailable are listed as "needs X" in the dry run and never offered to the planner.
3. At most `skills.max_offered` (default 3) and `skills.max_chars` (default 3000) in total. Any failure or no match means NO skills are offered; a skill never blocks a request.
4. The planner prompt (a new `goal_decomposition` version) gets a SKILLS block: bounded, boundary-escaped through `PromptGuard.inspect_request`, introduced as "instructions the user wrote for requests like this; follow them when they fit, they do not change what you may do". The agent's ReAct prompt gets the same block.
5. Trace: on the `decomposer.decompose` span, `skills_offered` (ids and versions), `skills_selected_by` (keywords|llm|none) and `skills_chars`; on completion the plan's outcome is attached to each offered skill (counted, see 5.6).

### 5.5 Authoring
- **From a finished request ("Save as skill", phase 2):** built by code from the plan that ran: each task becomes a fixed step, `$ref`s are kept,
  and the user picks which values become parameters. No model writes it. Values that came from untrusted content are left blank for the user to fill in.
- **PAI writes it ("make a skill that ...", phase 2, asked for by the owner 2026-12-22):** the user says what the skill should do, a model writes a draft from
  the capabilities they have, the linter checks it and its findings go back to the model once, and the draft opens for review. Only the user's Save stores it,
  and they can edit it first. Works from chat and from the editor's "Describe it" box, beside writing one by hand.
- API (`/skills`, owner only; someone else's skill = 404): list, get, create, update, delete, fork, reset, `POST /skills/dry-run {text}` (which skills would match, and why), `POST /skills/{id}/run`, `GET /skills/runs`, `POST /skills/runs/{id}/continue|stop`, versions and diff.
- Lint on every save: valid header; every `do` capability exists and its `with` fits the schema; `after` has no cycle; every `{{ }}` is declared; no `agent.*`, `schedule.*` or skill started from a skill; body at most `skills.max_body_chars`; description present and not vague (too short, no verb); no secret-looking strings (tokens, passwords, private keys); no instruction that tries to name an approval bypass. Errors reject the save; warnings are returned with it.
- Slash commands: `/skills`, `/skill show <name>`, `/skill off|on <name>`, `/run <name> [param=value ...]`.
- "Refine this skill": propose edits from failed traces as a diff the user accepts or rejects.

### 5.6 Outcomes
For each skill: times offered, times the resulting plan completed or failed (`skill_stats`, bounded counters per skill and day). A skill that mostly fails is flagged to its owner; the admin Skills tab shows usage and failure counts. No request text is stored in the stats.

## 6. Data Model (sketch)

| Table | Columns |
|---|---|
| `skills` | `id`, `user_id` (null = system; this name, so account deletion finds the rows), `slug`, `name`, `description`, `kind` (`procedure, guide`), `triggers` (JSON), `requires` (JSON), `parameters` (JSON), `body`, `steps` (JSON), `version`, `forked_from`, `forked_from_version`, `enabled`, `created_at`, `updated_at`; unique `(user_id, slug)` |
| `skill_versions` | `skill_id`, `version`, `body`, `steps`, `header` (JSON), `created_at` (bounded per skill) |
| `skill_runs` | `id`, `skill_id`, `skill_version`, `user_id`, `plan_id`, `parameters` (JSON), `status` (`running, waiting, completed, failed, stopped`), `current_step`, `started_at`, `finished_at`; pruned after `skills.run_retention_days` (30) |
| `skill_stats` | `skill_id`, `day`, `offered`, `completed`, `failed` |

A run executes the version it started with; editing the skill meanwhile changes nothing. Step results stay in the plan record, not here. `skill_versions` and `skill_stats` also carry `user_id`, so account deletion finds them.

Built-in skills are not rows: they are files, read at startup, and a fork copies the file's content into `skills` with `forked_from` set.

## 7. Frontend

Both looks (quiet and HUD) through `context.design` and `context.pai`; code in `frontend/lib/skills/` (state) and `frontend/lib/ui/skills/`.

```
Skills                       [+ New]        Weekly report                 [Run] [...]
Mine                                        1  calendar.list_events             fixed
  Weekly report   ran Fri, ok    [Run]      2  Find the issues I closed ...
  Morning brief   needs Gmail    [Connect]  3  Write the report          checkpoint
From PAI                                    4  Create a Gmail draft to {recipient}
  Research a topic               [Run]      Runs: Fri ok · last week failed at step 2
```

- **List** (its own entry in the More menu): mine and built-in, last result, what is missing.
- **Editor:** name, when to use it, guidance, and a reorderable list of steps. A step is typed in words; "Pin to a tool" turns it into a fixed call with a form
  made from the capability's schema (the Plugin test screen's form). Lint messages sit on the step they are about. No YAML in the app.
- **Run form:** one field per parameter, reusing the saved-prompt fill-in form (PAI-FE-009).
- **Live run in chat:** a checklist card built on the activity feed (PAI-FE-014): waiting, running, done, failed, skipped, each with time and result line; Stop at any time.
  A checkpoint shows the result with *Continue*, *Change ...*, *Stop*.
- **Save as skill** on any finished multi-step request.
- **Leaving the app:** a waiting run sends a notification that opens it.
- **Web:** the same checklist and checkpoint buttons in the web chat, and a Skills list with Run in the user pages. Editing starts in the app only.
- **Admin:** Manage > Skills: built-ins, use and failure counts, never a user's text.

New events on the existing chat stream: `skill.run` (steps and states), `skill.step`, `skill.waiting`. An older app ignores them and still gets the final reply.

## 8. Security Model

- **No authority.** A skill only decides what is *proposed*, and for a procedure in which order. `PlanVerifier`, risk levels, `requires_confirmation` (decided at run time from the manifest, grants and taint), the remote-access switches and device ownership are untouched. A test must prove that a skill naming `shell.exec` or a foreign device changes nothing about authorization.
- **Trust levels.** Built-in (repository, reviewed) and admin-shared are trusted structure. A user's own skill is the user's own wording. Anything imported or shared between users is untrusted: boundary-wrapped data, run through the prompt guard, and never placed in the instruction part. Taint: a skill is not a data source for `$ref`, so it never taints a plan by itself; what its steps read (mail, files, web) taints later steps as usual.
- **Write paths.** Only an authenticated owner (or an admin for shared skills) can create or edit; model, tool, web and assistant text can never store a skill. "Save this run as a skill" and "refine" produce a draft the user saves.
- **Privacy.** Skills hold instructions, never user data or secrets (linted). A shared skill is visible to all users, so the admin UI warns before publishing. Per-user skills are never read by another user, and never sent to a model unless selected for that user's request.
- **Audit.** Create, edit, delete, fork, enable/disable, run start and end are audit events; each action a run performs is audited as usual.
- **Voice.** A skill can be started by voice; risky steps still need approval on screen.
- **Limits.** Per-user skill count and size caps, selector cost cap, and a failing or slow selector means no skills, never an error.

## 9. Implementation Status

Phase 1 is built. Order (each line is one PR unless noted):

| Phase | Backend | Frontend |
|---|---|---|
| 1 (built) | Loader, tables, store, linter, `SkillRunner` over `HierarchicalRun` (worded and fixed steps, parameters), `/skills` API and run routes, `/run`, events, `skills.enabled` (off), no-authority test | Skills list, run form, live checklist |
| 2 (built) | PAI drafts a skill from a description, checkpoints and waiting runs, "Save as skill" from a finished plan, trigger phrases | Editor with "Describe it", draft review in chat, checkpoint card, Save as skill, notification |
| 3 (built) | Guides: selector, SKILLS block in a new `goal_decomposition` version and in the agent prompt, dry run, forks and update diff | Guide editing, "which skill matches?" |
| 4a (built) | Schedules for fixed skills | "Run it on a schedule", skills in the automation editor |
| 4b (built) | Run and failure counts | Admin page, web Skills list |
| Later | Admin-shared skills, import from a file, scheduled worded steps | |

Phase 1 does not depend on integrations: it is useful with files, notes and web search. First built-ins: *Research a topic* (web search,
summary, note), *Check my server* (system, disk, containers), and *Morning brief* once Calendar and Gmail are connected.

What phase 1 built, and where it differs from the text above:

- `SkillStrategy` pins the steps for the request (`own_outline`): no route classification, no "try again" or pending-question handling, and a newer chat
  message neither amends nor replaces the run (`busy_session_policy`).
- A step is planned with only its own words and the guidance as the goal, so a device or file another step names cannot steer it.
- Before anything runs: the required plugins, and the capability of every fixed step (not of an `on_failure: continue` step), must be available now.
- A built-in skill's folder is its short name, and a user cannot take that name, so `/run <name>` means one skill. The name may be typed with spaces.
- `/skill off` worked on the user's own skills only; since phase 3 also on a built-in one, for that user (table `skills_off`).
- `skill_runs` keeps `request_id` (known at the start, and the key of the trace and plan records) instead of `plan_id`. `skill_versions`, `skill_stats`, `forked_from`
  and guides (`kind: guide`) come with the phases that use them.
- Steps that read an earlier step's result need `orchestration.task_references`; without it the save and the run are refused in plain words.
- The app has a Skills tab (group Automate) in both looks: list with what is missing and the last result, a page per skill (steps, guidance, last runs, on/off
  and delete for the user's own) and a form for the values. Run sends the `/run` message to the Assistant, so approvals, history and Stop are the chat's own.
  The form shows each parameter's description and default, which the saved-prompt form (PAI-FE-009) has no room for, so it is its own dialog.
- The checklist card sits above the activity feed, which keeps showing the tool calls inside a step. The web chat ignores the two new frames until phase 4.

What phase 2a built (PAI writes a skill, and the editor):

- `skills/draft.py`: the route `skill_draft` and the prompt `skills.draft` turn a description into a `SkillDraft`, or change one. It gets the tools the user has
  now, and the linter's findings go back to it once. A draft that still has errors is shown with them; it cannot be saved until they are fixed.
- In chat, "make me a skill that ..." is read by a fixed pattern (no model) as `/skill new <what>`; `/skill change <what>`, `/skill save` and `/skill discard`
  follow. The pattern needs "a skill" plus "that / to / for / called ...", so other sentences about skills are ordinary requests.
- **Nothing is stored before the user's own save** (`/skill save`, or Save in the editor). The unsaved draft is held in memory, one per user, and is lost on a
  restart. `GET /skills` returns it as `pending`, so a draft made in chat opens in the app.
- `POST /skills/draft` (429 at the usage limit), `DELETE /skills/draft`. The call counts as the user's usage.

What phase 2b built (Save as skill, start phrases, the form for a fixed call):

- `skills/from_plan.py` (pure, no model): the newest request of the chat that did something becomes a draft. Each action is a fixed step, each `$ref` points
  at the matching step. Only a request whose every plan completed and met its goal qualifies; one that used `agent.*` / `schedule.*` does not.
- **Untrusted text is not copied.** A value of a second or later stage was chosen after reading results, so unless it is a number, a yes/no or the user's own
  words it becomes a required parameter, and that step's title is dropped.
- A request planned as a script whose script worked something out (a value, a condition, a loop) becomes ONE step in the user's own words, with a warning that it is
  planned anew at every run (since 2027-01-02). Over 300 characters, or with `{{` in it, it is refused with the reason.
- A call that cannot be repeated as it is (once per item, or a value that would read as a placeholder) becomes a step in words, as does what reads it.
- The device an action ran on is not kept; the draft says so on that step.
- Chat: "save this as a skill [called X]" is `/skill from-last [X]`. The app shows **Save as skill** under the newest reply; it sends the same command.
- `skills/phrases.py`: a message starts a skill only when the whole message is one of its phrases (case and punctuation aside), and never while PAI waits for
  the answer to a question. A phrase needs two words, may not be a retry or a yes, and may start one skill only. Section 5.3's softer offer
  ("Run *Weekly report*?") is not built.
- Editor: start phrases, and each value of a fixed call as a field, with "Ask for this at every run" to turn it into a parameter.

What phase 2c built (checkpoints):

- **Nothing waits in memory.** A checkpoint ends the request with the step's result and the question; the run becomes `waiting`. "Continue" is a new, ordinary
  request that rebuilds the outline and the earlier results from the plan records and task attempts (`skills/pause.py`), so a restart loses nothing, no
  step runs twice, usage limits and Stop apply as usual, and no approval is carried over. All requests of a run file their plans under the first one's id.
- A checkpoint counts only when its step succeeded and steps are left; on the last step the linter warns. Steps running side by side finish first.
- Answers (`skills/entry.py`, fixed words, no model): `/skill continue [name]`, `/skill redo <what>`, `/skill stop [name]`. In the chat where the run waits,
  exactly "continue" / "go on", "stop", and "change it: ..." mean the same. A plain "yes" does not, and anything else is an ordinary request; the run keeps
  waiting. With a name, a run can go on in another chat, and its next question is then answered there.
- "Change it" plans that step again with the user's note in the goal and the earlier result as data (tainted when that was). A fixed step has one result, so
  it is refused with the reason, and the app shows no *Change it* there.
- Two answers at once: the first moves the run on in one conditional update, the second is told it was answered.
- `skill_runs.session_id` and `waiting_since`; waits older than `skills.checkpoint_timeout_hours` end as `stopped` when next looked at.
- The stream frame `skill.waiting` {step, question, can_change}; the feed entry "<skill> is waiting for you". App: *Continue*, *Change it*, *Stop here* under the
  reply, *Continue* on the Skills list, and "Stop after this step and ask me" in the editor. The web chat shows the question and the words to answer with.
- Limits: the buttons are only under the reply that just arrived (after reopening the app, type the answer or use the Skills list); a spoken reply gives the
  result, and the question is only in the written one.

Also in phase 1:


What phase 3 built, and where it differs from 5.1 and 5.4 (`src/pai/skills/guides.py`):

- **Words only, no model.** A guide fits when a whole phrase of it is in the request, or a word of its name or phrases, or two words of its description
  (generic words do not count). The small model call for doubtful cases was left out: it would add a wait to every planned request, and a miss is cured by adding
  a phrase, which "Which skill fits a message?" (`POST /skills/dry-run`) shows. No `skills_selected_by` therefore.
- The block is called GUIDES, sits after the capability list (`goal_decomposition` v1.3.23, `agent.react` v1.3.0) and is absent when nothing fits: the prompt is then
  byte-identical to the version before. Boundary tokens are always escaped, also with the prompt guard off. Limits: `skills.max_offered` (3), `skills.max_offered_chars` (3000).
- Trace: its own span `skills.guides` (`skills_offered`, `skills_unavailable`, `skills_chars`) instead of attributes on `decomposer.decompose`, because agents use it too.
- A guide is never run, never starts from a phrase, and has no steps or values.
- **Copies** (`POST /skills/{id}/copy`): the copy takes the built-in's name and place for that user; deleting it is the reset. When PAI has a newer version, the list says so
  (`update_available`), `GET /skills/{id}/original` gives the changed lines and `POST` takes it or keeps the copy.
- `skill_versions` was not built: the difference is taken from the built-in file, and nothing else needed old versions.

What phase 4a built (`src/pai/skills/scheduled.py`):

- A skill is one more schedulable action, `skill.<skill id>`, so its schedule uses the same routes, standing approval, missed-run rules, "Run now" and app editor as
  any other. `GET /schedules/capabilities` lists every process with a form for its values, or the step that prevents it.
- It can be scheduled when each step is a fixed call without a checkpoint that passes `ScheduleValidator.preflight`. That excludes a step reading an earlier result (`$ref`):
  its value cannot be checked in advance. The steps that need a device must all fit one device.
- The scheduler runs the steps one after another, each as its own task with every gate. No model takes part, and no reply is written: the results are in the schedule's history.
- The steps, as written, are stored with the schedule (`_steps`) and are part of what the user approves. When the skill's calls change, an approval given for
  the old ones ends and the schedule is skipped until it is approved again. A new label or description changes nothing.
- When it ends, the user gets a notification (feed, and a push where that is set up): the schedule's title and whether it finished. The same end within 30 minutes of the last run is not
  announced again, so a skill that runs every few minutes is heard of only when something changes. A run that could not start (a missing device, a changed skill) is in the history only,
  except that a missing approval is announced as before.
- A run is in `skill_runs` like any other. A skill that is deleted, switched off or lacks a value runs nothing and the schedule says why.

What phase 4b built, and where it differs from 5.6:

- **No `skill_stats` table.** Runs are counted from `skill_runs`, which are kept `skills.run_retention_days` (30). A second store of the same facts would have to be kept in step.
  How often a guide was offered is not counted; the span `skills.guides` has it per request.
- **A skill that mostly fails** is pointed out to its owner (`mostly_fails` in `GET /skills`; app list and page, web list): at least 3 runs of the current version ended and more
  than half failed. Changing the skill starts the count again. A run also counts as failed when only the reply could not be written.
- **Admin, Manage > Skills** (`GET /admin/skills`, read only): per built-in skill the runs, users, failures, and how many accounts switched it off or copied it. Of the
  skills people wrote only totals, never a name, a step or an account.
- **Web Settings, Skills** (`api/user/skills-settings.js`): the list, on/off, *Run* with its values, *Continue*. A run is an ordinary chat message, handed to the chat page through the
  tab's `sessionStorage`. It is not in the address on purpose: a link could then start something.
- **Web chat** (`api/user/skill-run.js`): the live checklist, and *Continue*, *Change it*, *Stop here* under a checkpoint. Writing, editing, copying and scheduling stay in the app.

Also from phase 1:

- Runs left open by a stopped server are marked `stopped` at startup and go back to `running` if the plan is resumed.

## 10. Testing and Validation

Phase 1: `.venv/bin/python -m pytest tests/skills -q -n 4` (definition and linter, the run on the real engine, the API on the real app); `flutter test test/skills` (reading, the `/run` message, the checklist, the screens in both looks).

Procedures: order is kept for worded and fixed steps; no step is added, dropped or reworded; a fixed-only skill makes zero planner calls (counted on a fake); a denied step
stops the run; `on_failure: continue` skips only dependants; a checkpoint survives a restart and runs nothing twice; a missing connector runs nothing; a skill
edited during a run does not change it; a schedule with a worded step is refused. Widgets in both looks for every run state.

Phase 3: `tests/skills/test_skill_guides.py` and the group "guides and copies" in `frontend/test/skills/skills_test.dart`.

Phase 4b: `tests/admin/test_admin_skills.py`, `tests/server/test_web_skills.py`, `tests/admin/js/{skills_model,web_skills}.test.mjs`; the three pages were also driven once in a real browser against a throwaway server (2026-12-23).

Phase 4a: `tests/scheduler/test_skill_schedules.py`, `test_a_skill_runs_on_a_schedule_on_the_real_app` and `frontend/test/schedules/skill_schedule_test.dart`.

Guides and storage: header parsing and lint cases (unknown capability, oversize, secret-like text); selection cap and the "any failure means none" rule; fork / reset / upstream-update flows; owner-only access (404 for someone else's); prompt block rendering and boundary escaping; the no-authority test (a skill that tells the planner to skip approval or name a forbidden capability leaves the verifier and the confirmation gate unchanged); a live check against the planning model that a matching skill is followed and a non-matching one is not.

## 11. Known Limitations and Future Work

- A worded step is still planned by a model: order is guaranteed, *how* the step is done is not. Pin it when it must be exact.
- Each worded step costs at least one planner call (budget `hierarchical_max_planner_calls`, 14 by default, must cover 20 steps plus one retry each for skills).
- Guides are advisory: the model can ignore one. Whether the planning model follows a fitting guide has not been measured with a real model yet.
- A guide reaches the planner and agents, not the step that writes a chat reply: an answer that needs no plan (or the wording of a reply) does not follow it.
- "Make me a skill that ..." writes processes only; a guide is written by hand.
- The `hierarchical` strategy has been verified with fakes and tier runs, not as the default path; phase 1 is its first everyday use.
- Description quality decides selection. The dry run and failure counts are the feedback loop; embedding-based ranking is a later option if keywords miss.
- On a schedule, a step cannot use an earlier step's result, so *Research a topic* cannot be scheduled.
- PAI cannot schedule a skill from chat yet; it is done in the app.
- Decided in 0.2 (proposed to the owner): no admin-shared skills in the first version; built-ins are repository files only; a missing required parameter is asked before the run starts.

## 12. Change History

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-13 | First design (proposal), written from the design discussion. Not implemented |
| 0.11 | 2027-01-02 | With `orchestration.plan_language: script` a worded step is written as a script (PAI-ORCH-044, section 7); "Save as skill" keeps a request whose script worked something out as one step in the user's words |
| 0.10 | 2026-12-23 | A notification when a scheduled skill ends |
| 0.9 | 2026-12-23 | Failure counts, admin page, web Skills list and web checklist (phase 4b); `skill_stats` not built |
| 0.8 | 2026-12-23 | Skills on a schedule (phase 4a); phase 4 split in two |
| 0.7 | 2026-12-23 | Guides, the dry run and own copies of built-in skills (phase 3) |
| 0.6 | 2026-12-23 | Checkpoints: a run stops, asks, and goes on in a new request (phase 2c) |
| 0.5 | 2026-12-23 | "Save as skill", start phrases, values of a fixed call in the editor (phase 2b) |
| 0.4 | 2026-12-22 | PAI writes a skill on request, and the app editor (phase 2a) |
| 0.3 | 2026-12-22 | Phase 1 built; "PAI writes the skill" moved from phase 4 to phase 2 at the owner's request |
| 0.2 | 2026-12-22 | Procedures added (ordered steps run through `HierarchicalRun`, fixed steps, checkpoints, run records), frontend designed, integrations used by steps; replaces routines (PAI-AGT-006 Part A); open decisions settled |

## 13. References

- [staged_planning.md](dag_planner/staged_planning.md), [plan_checks.md](dag_planner/plan_checks.md), [task_references_design.md](dag_planner/task_references_design.md)
- `src/pai/planning/capability_select.py` (selection pattern), `src/pai/security/llm_guard.py` (`PromptGuard`), `src/pai/memory/safety/` (why model text never becomes a stored procedure)
- `TODO.md`, section "Skills (PAI-ORCH-023)"
