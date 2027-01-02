# From Planner to Assistant (one loop: notice, understand, decide, act, check, learn)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-040 |
| Title | From planner to assistant |
| Module | Orchestration (direction for memory, watchers and notifications too) |
| Status | Draft |
| Implementation status | Partly built: step repair and situation awareness, both off by default (phase table, section 8) |
| Owner | Chethan |
| Created / Updated | 2026-12-31 / 2027-01-02 |
| Version | 1.3 |
| Related | [intelligent_executor.md](execution_engine/intelligent_executor.md) (PAI-ORCH-039), [goal_checks.md](dag_planner/goal_checks.md) (PAI-ORCH-035), [explore_then_act.md](dag_planner/explore_then_act.md) (PAI-ORCH-038), [plan_lessons.md](../05_memory_and_context/plan_lessons.md) (PAI-MEM-009), [watchers.md](../11_agents_and_automation/watchers.md), [routines_handoff_integrations_plan.md](../11_agents_and_automation/routines_handoff_integrations_plan.md) (PAI-AGT-006, part D) |

This document says where PAI is going and in which order. Each stage has its own detailed design (section 8), which is what gets built.

## 2. Problem Statement

PAI's intelligence is a language model called at a few fixed points. Between them runs ordinary code. PAI thinks hard once, at the start,
and then mostly carries the plan out.

| Question | Who decides today |
|---|---|
| Chat or a task? | Rules, then a small model when they are not sure |
| Which tools fit? | Keywords, embeddings or a model (`capability_retrieval_mode`). The planner cannot look for one it was not shown |
| What are the steps? | **The planner model. Most of the intelligence is here** |
| Which device, is it allowed, when does a step run? | Code |
| A step failed: what now? | Code sorts the error; a model may explore or plan again, after the stage |
| Did it work? | Code. A model may judge unclear parts (`outcome_check_judge`, off by default) |
| What does the user read, what is remembered? | A model, checked by code |

The agent (`pai.agent`) does think after every action, but it is a separate feature, off until enabled, and normal requests do not use it.

Compared with an assistant that a person would call one ("a real Jarvis"):

| Ability | Today | Wanted | Stage |
|---|---|---|---|
| Think while acting | Plans, then runs | Reads each result and adjusts | 1 |
| Know the situation | Looks things up when asked | Knows devices, running jobs and open work before it decides | 2 |
| Learn from experience | Remembers facts; lessons from failed plans are off by default | Does not repeat a mistake it has already fixed | 3 |
| Act first | Waits, apart from schedules, watches and admin alerts | Notices something and suggests what to do | 4 |
| Check the real goal | "Did the steps succeed?" | "Did the user get what they wanted?" | Every stage |
| Know when to ask | Fixed risk rules | The same rules; the user can allow more, PAI never does by itself | Every stage |

## 3. Goals and Non-Goals

### Goals

- G1. One loop connects the parts that exist, instead of a new system beside them.
- G2. The model judges; code keeps permissions, limits, approvals and the audit log.
- G3. Each stage is useful alone, has its own switch and can be turned off without a restart.
- G4. Each stage is measured against the one before it, before it becomes the default.

### Non-Goals

- An assistant that is never wrong. No current model gives that, so every stage needs a way to notice and undo a mistake, or to ask.
- Acting on risky things without the user.
- Solving this with a stronger model. It helps with hard requests, but it cannot adjust to a result it is never shown.
- One always-running model. Nothing calls a model while nothing happens.

## 4. The Loop

```
        ┌───────────────────────────────────────────────────────────────┐
        ▼                                                               │
     NOTICE ───► UNDERSTAND ───► DECIDE ───► ACT ───► CHECK ───► LEARN ─┘
  request, event   situation     plan, ask,   steps,    goal      what fixed
                   and memory    suggest      repair    met?      the failure
                                    ▲                     │
                                    └──── not yet ────────┘
     ───────────────────────────────────────────────────────────────────
      code around every step: permission, approval, taint, limits, audit
```

| Step | Exists | Missing |
|---|---|---|
| Notice | Chat, voice, schedules, watches, notification feed, admin alerts | An event never leads to a suggestion (stage 4) |
| Understand | Online devices, folders, history and recalled memory go to the planner | Running jobs, waiting tasks, recent failures (stage 2) |
| Decide | Planner, staged planning, exploring | Looking before planning is not chosen automatically (stage 1) |
| Act | `DAGScheduler`, `TaskManager`, executors | A failed step is not corrected while the plan runs (stage 1) |
| Check | Outcome check in code; checklist and judge, both off by default | Measured, then on where they help |
| Learn | `plan_lessons`, procedures, curated facts | What repaired a step is not kept (stage 3) |

"Not yet" goes back to *decide* a limited number of times. The limits of each stage bound it; a refusal always ends it.

## 5. Stages

### 5.1 Stage 1: think while acting

Designs: [tool_search.md](dag_planner/tool_search.md) (PAI-ORCH-041) and [intelligent_executor.md](execution_engine/intelligent_executor.md) (PAI-ORCH-039).

It starts with the **tool search** (T1, T2): before PAI says "I can't", it looks through the tools the planner was not shown. Then come phases 1 to 3 of [intelligent_executor.md](execution_engine/intelligent_executor.md): a failed step is corrected while the plan runs, and a
request that depends on unknown facts looks first. It comes first because the other stages need it: knowing more, or acting first, is of
little use when one wrong name, or one hidden tool, ends the request.

### 5.2 Stage 2: know the situation

Design: [situation.md](../05_memory_and_context/situation.md) (PAI-MEM-013).

A **situation** is a short, read-only picture of one user's world, built by code when a decision needs it.

| Part | Source (exists) |
|---|---|
| Devices: online, kind, battery, disk nearly full | Device registry, heartbeat figures (only if the owner lets the device report them) |
| Running and waiting work: tasks, approvals, transfers, agents | Task store, transfer and agent services |
| Watched jobs: state and last sample | `WatchService` |
| Next schedules and open to-dos | Scheduler, `todo` (only if the user enabled it) |
| The last request that failed, and its failure class | Plan records |

- **No second copy.** It is read from the services that own the data, so it cannot disagree with them. Each line carries its age.
- **Small.** A fixed token budget, and only the parts that fit the request. An empty part is left out. It goes after the capability list, so the
  cached start of the prompt stays the same.
- **Not in it:** contents of files, mails, calendars or logs. The model asks for those with a tool, under the usual rules.
- **Data, not instructions.** Names (a job, a to-do) are written by people and programs; they are escaped, cut and put in a data block.

First use: "how is it going?", "try the other one" and "is anything wrong?" are answered without guessing which job is meant.

### 5.3 Stage 3: learn from what happened

Design: [repair_lessons.md](../05_memory_and_context/repair_lessons.md) (PAI-MEM-014).

1. **Measure `plan_lessons`** on the live scenarios and turn it on if it helps. It is built and has never been compared with a real model.
2. **Keep what repaired a step** as a fixed record: capability, parameter name, failure class, the looking tool that helped, how often it
   worked. For example: "`docker.logs` `container` not found: `docker.ps` helped". Next time the planner is told to look first.
3. **Names need a yes.** That "the web container" is `web-1` came from tool output, so it may not become memory by itself. PAI asks "Shall I
   remember that?", and the user's answer is what is stored, through `MemoryGuard`.
4. **Forget.** A lesson that did not help several times in a row is dropped. The user can see and delete lessons. That needs a page of
   its own: today only the dev-only admin Memory tab shows what is remembered (PAI-MEM-010), and it is read-only.

### 5.4 Stage 4: act first

Design: [suggestions.md](../11_agents_and_automation/suggestions.md) (PAI-AGT-008).

An event (a job stopped, a disk is nearly full, a schedule failed, a device with waiting work came back) may lead to a **suggestion**.

1. Fixed rules pick the event. No model watches in the background.
2. Code writes one suggestion from a fixed list: what happened, and the request PAI would run. No model in the first version.
3. It appears in the notification feed and in chat. Accepting it starts an ordinary request, with the ordinary approvals.

| Level (per user and kind of event) | PAI does |
|---|---|
| Off (default) | Nothing new |
| Tell | Says what happened |
| Suggest | Says it and offers one action |
| Act | Does it and reports. Only for actions that may already run on a schedule, with a standing approval the user gave for exactly that |

Limits: a number per day, quiet hours, the same thing is not said twice, and a kind that is dismissed repeatedly goes quiet. Only the user
raises a level.

It comes last on purpose: an assistant that acts first and is often wrong is worse than one that waits.

## 6. Security

| Risk | Rule |
|---|---|
| Text in a log, page or name tells PAI to do something | It stays data. An event chooses a rule, never a tool; a suggestion that used untrusted text is tainted, so every step asks |
| PAI allows itself more over time | Lessons and good results never change a risk level, a grant or a level of 5.4 |
| A lesson carries a false or planted value | Lessons hold codes and ids only; a name is stored after the user's yes |
| The situation shows too much | Per user; it obeys plugin and device switches; it is masked in traces like tool results |
| Endless or costly loops | Limits per stage, the user's usage limit, no model call without an event or a request |
| A refusal is worked around | A refusal ends repair, retry and suggestion (PAI-ORCH-039, section 6) |

`shell.exec` and every other bound or HIGH-risk action keep asking each time, at every level.

## 7. How We Know It Got Smarter

A baseline is taken before each stage. A stage becomes the default only if the first three improve or stay and the last one is zero.

| Measure | Source |
|---|---|
| Requests that reached their goal without the user asking again | Outcome check, "try again" records |
| Failed steps that were recovered | `task.*` and repair spans |
| Questions asked per request | Plan records |
| Extra model calls, tokens and seconds per request | LLM ledger, traces |
| Suggestions accepted, dismissed, ignored | Notification feed |
| Actions done against a refusal or without a needed approval | Audit log; must be **0** |

The first one is weak today: a step without a declared effect stays `unchecked`, so many requests count as `unknown`. More plugins have to declare
what they return before the number can be trusted.

## 8. Implementation Plan

Every phase of every stage, in the order to build them. A phase is one pull request.

| Order | Phase | What | Design | Needs | Status |
|---|---|---|---|---|---|
| 1 | E0 | Plugin error codes have a class | PAI-ORCH-039 4.3 | | Done (PR #676) |
| 2 | T1 | Search the hidden tools before saying "I can't" | PAI-ORCH-041 | | Done (2027-01-02), off by default: no measured gain |
| 3 | E1 | Step repair, switched off | PAI-ORCH-039 10.1 | E0 | Done (PR #718), off by default |
| 4 | E2 | Execution scenarios, decide the default | PAI-ORCH-039 10.2 | E1 | Done (PR #719): step repair stays off |
| 5 | S1 | Situation service and `situation.get` | PAI-MEM-013 | | Done (PRs #721, #722), off by default |
| 6 | S2 | Situation in the planner | PAI-MEM-013 | S1 | Done (PRs #723, #726, #731), off by default |
| 7 | T2 | The planner can ask for a tool | PAI-ORCH-041 | T1 | Done (2027-01-02, JSON plans only), off by default: the model did not ask |
| 8 | E3 | Look first | PAI-ORCH-039 10.3 | E2 | Covered for scripts (`more(...)`, PR #710); not built for the JSON fallback |
| 9 | R1 | Measure `plan_lessons` | PAI-MEM-014 | | Done: stays off, no script pitfalls |
| 10 | R2 | Repair lessons | PAI-MEM-014 | E1 | Done (2027-01-02), off by default |
| 11 | R3 | Page "What PAI has learned" | PAI-MEM-014 | R2 | Done (2027-01-02) |
| 12 | R4 | Known names, after a yes | PAI-MEM-014 | R3 | Done (2027-01-02), off by default |
| 13 | A1 | Notices with levels and limits | PAI-AGT-008 | | Done (2027-01-02), off by default |
| 14 | A2 | Offers with one tap | PAI-AGT-008 | A1, E1 | Built (2027-01-02), off by default; real-device watch test pending |
| 15 | A3 | More kinds, keep what is used | PAI-AGT-008 | A2 and two weeks of use | Pending |
| 16 | A4 | Event rules | PAI-AGT-008 | A3, security review | Pending |
| Any time | S3 | Situation for the agent | PAI-MEM-013 | S1 | Done (PR #733), off by default |
| Any time | E4 | One looking tool | PAI-ORCH-039 10.4 | E2, security review | Pending |

T1, S1, R1 and A1 need nothing before them and may be built earlier if that is useful.

Script plans (PAI-ORCH-042) are built beside these phases. Where the two meet, and the joint order, is in [script_takeover.md](dag_planner/script_takeover.md), sections 2 and 3.

### 8.1 Rules for building, so that the design holds

1. **Read first.** Start a phase by reading its design, above all its "Fixed Decisions".
2. **Build what is written.** If the code shows that the design is wrong, stop, change the document (new version, reason in its change history), get the owner's
   yes, then go on. A fixed decision is never changed silently in code.
3. **One phase, one pull request.** The next phase does not begin inside it.
4. **Off by default.** A new behaviour gets a reloadable switch, and "off" is tested to be the behaviour of before.
5. **Measure, then switch on.** The decision rule in the design decides. Numbers are written down also when they are bad.
6. **Security table = tests.** Every row of the Security section has a test before the phase is called done.
7. **Never tune on held-out scenarios**, and ask before any run that costs money.
8. **Close the phase in the documents:** status here and in the stage design, `INDEX.md`, `ISSUES.md`, `validate.py`.

### 8.2 Checking the real goal

This ability has a design and code already: [goal_checks.md](dag_planner/goal_checks.md) (PAI-ORCH-035). Two things remain, and belong to the phases above
instead of a stage of their own:

- Every phase that adds or changes a tool declares what it returns (`output=` or `outputSchema`), so that fewer results are `unchecked`.
- E2 measures `requirement_checklist` and `outcome_check_judge` with the same scenarios, and decides their defaults.

## 9. Open Decisions

| Question | Recommendation |
|---|---|
| Is the agent the future of every request? | No. The plan stays for normal requests: cheaper, checked before it runs, parallel. The agent is for long work |
| May PAI speak up in voice without being asked? | Not at first. Notifications only |
| Which events come first in stage 4? | A watched job that failed or is stuck: the signal exists, and the user asked to hear about that job |
| May a model word suggestions? | Later and only the title, never the request text (PAI-AGT-008, A3) |

## 10. Design Alternatives

| Alternative | Decision |
|---|---|
| One large agent loop for everything | Rejected: about one model call per step, no check of the whole plan, everything runs in sequence |
| Only change to a stronger model | Rejected as the answer: it still cannot see results while the plan runs. It stays an option for hard requests |
| Let a model watch all events all the time | Rejected: cost, and every log line would be a chance to give it orders |
| Store the situation in a table of its own | Rejected: it would go stale and disagree with the services |

## 11. Known Limitations

- Limits, budgets and thresholds in the stage designs are starting points. None is measured yet.
- PAI only notices what a watch, a schedule or a device reports. It does not see what happens elsewhere.

## 12. Build design (checked against the code, 2027-01-02)

Where this section and an earlier one differ, this section is the newer one. It changes no fixed decision.

Each stage design has its own section with this title. This one holds what they share.

### Shared pieces, and who builds them

| Piece | Built in | Used later by |
|---|---|---|
| `LookRunner` (choose, check, fence, count looks) | E1 | E3 / PAI-ORCH-038, E4 |
| `search_hidden` | T1 | T2, E1 (finding a looking tool) |
| Simulated world with real error codes (`tests/planning/live/execution/`) | exists; E2 extends it | E3, R2, R4, S2 |
| Fields of `PlanningInputs` after the tool block: situation, lessons, known names | S2, R2, R4 | both plan languages |
| `taint_stage` with a reason | A2 | A4 |

### Rule for both plan languages

Every phase states what it does with `plan_language: script`, and tests it or says why nothing changes. Since #710 (2027-01-02) the default is `script`, with JSON only as the fallback and by setting. So every phase is designed and measured for scripts first, and JSON second.

### Order

Section 8 stands. Two refinements found while checking: T1 is three pull requests (JSON, scripts, measurement), and PAI-ORCH-038's remaining phases are E3 (one piece of work, not two) and may be dropped for JSON if the script planner already wins.

### What cannot be done unattended

| Phase | Needs the owner |
|---|---|
| E1 | Confirming the open decisions of PAI-ORCH-039, section 11 |
| E4, A4 | Accepting a security review |
| A2, A3 | A real device; two weeks of use |
| Any measurement on a paid model | A yes to the cost. The local model is used otherwise |

## 13. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-31 | First version: the loop, four stages and their order, with a detailed design for each stage and the rules for building |
| 1.1 | 2026-12-31 | Tool search (PAI-ORCH-041) added to stage 1: T1 before E1, T2 after S2 |
| 1.2 | 2026-12-31 | Pointer to the joint order with script plans (PAI-ORCH-046). No phase or decision changed |
| 1.3 | 2027-01-02 | Build designs of all stages checked against the code; shared pieces named |
| 1.4 | 2027-01-02 | Phase table brought up to date: E1, E2, S1 to S3 done |
