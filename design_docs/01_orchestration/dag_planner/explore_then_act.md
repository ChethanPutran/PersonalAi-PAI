# Explore, Then Act (step-by-step planning for exploratory requests)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-038 |
| Title | Explore, then act |
| Module | Orchestration, planning |
| Status | Approved |
| Implementation status | Partial: after a failure (on by default); not by name, not from `auto` |
| Owner | Chethan |
| Created / Updated | 2026-12-30 / 2027-01-02 |
| Version | 1.5 |
| Related | [planning_strategies.md](planning_strategies.md) (PAI-ORCH-031), [staged_planning.md](staged_planning.md) (PAI-ORCH-018), [replan_on_failure.md](replan_on_failure.md) (PAI-ORCH-022), [react_agent_runtime.md](../../11_agents_and_automation/react_agent_runtime.md) (PAI-AGT-001) |
| Implementation references | `src/pai/planning/explore.py`, `src/pai/orchestration/{explore_flow,explore_repair,recovery_flow}.py`, `src/pai/tasks/private_data.py`, `prompts/planning/explore` |

## 2. Problem Statement

The planner writes every step before anything has run. When a request depends on what is really there, it has to guess.

Example, 2026-12-30: "Search the web for the latest stable Flutter release, compare it with the version in
`<home>/Desktop/flutter_sdk/flutter` on my desktop, and if mine is older, create a checklist file of upgrade steps and
open it." The plan had to name the file that holds the version before anyone had looked in the folder. (That run failed
first on the desktop's folder settings, ISS-0485 and ISS-0486; a folder read as a file, ISS-0487, is the next obstacle.)

A step-by-step loop (one action, see the result, choose the next) does not have to guess: a wrong path is an error it
reads and corrects. It costs about one model call per step, so it must not become the way every request runs.

## 3. Goals and Non-Goals

### Goals

- A request that depends on unknown facts gets them by looking, before its actions are planned.
- Simple requests keep today's cost: no extra model call.
- No approval, permission, taint or audit rule gets weaker.
- Whether it is worth its cost up front (from `auto`) is measured before `auto` may pick it.

### Non-Goals

- Replacing the planner, or the user's long-running agents (`agent.start`).
- Working a screen, a browser form or anything else where acting and looking alternate: that stays with the agent.
- Changing anything while exploring.

## 4. Current Implementation

| Piece | What it does | Limit for this problem |
|---|---|---|
| `single_shot` | One planner call writes the whole plan | Guesses |
| `staged` (also picked by `auto`) | Plan, run, plan the rest from the results; 2 stages by default, 4 at most | The finding stage is itself planned blind: a wrong path in it ends the stage |
| `replan_on_failure` | One replacement of the failed part, only for failures of the call itself | One more guess (`replan_max_attempts` 1 by default) |
| Agent (`pai.agent`) | A real think, act, observe loop | See below |

Why an exploratory request is not simply handed to the agent:

- The agent may never use `transfer.*`, `watch.*`, `channel.*`, `chat.*` or `agent.*` (`DENY_PREFIXES`), so "... and send it to my phone" could not finish.
- One click can approve its other tools for the session, for any parameters (ISS-0197, open).
- `execute_action`, its path to a capability, does not mark values that came from untrusted output (`tainted_inputs`). Planned steps have that protection.
- It is a plugin the user must switch on, it runs in the background, and its result arrives beside the chat, not as the reply.

## 5. Proposed Design

### 5.1 Idea

Split the request by what is risky, not by topic:

```
goal ──► EXPLORE: a short loop with READ-ONLY tools ──► findings
              look, read the result, choose the next look
                                                         │
                          ┌──────────────────────────────┴──────────┐
                          ▼ nothing left to do                      ▼ something to do
                    REPLY from the findings            ACT: one normal plan, made from the findings
                                                       (verifier, approvals, taint, transfers) ──► REPLY
```

The loop never changes anything. Every action still comes from a checked plan. ACT is the existing second stage of
staged planning (`_run_next_stage`), so its data block, taint and reply handling are reused as they are.

For the Flutter request: `web.search` → `files.list` on the folder → `files.read` on the version file it saw → finish.
Then one plan writes the checklist and opens it, or, when the version is current, the reply says so and nothing is planned.

### 5.2 When it runs

Built in this order; each step is useful alone.

1. **By name:** `orchestration.planning_strategy: explore`, for tests and comparison.
2. **After a failure:** when `RecoveryFlow` may replan and the failed step only reads, explore instead of guessing once more. The same after an approved `shell.exec` that ran and ended with an error (`command_failed`, ISS-0498): the model sees the end of what it printed and looks with the same read-only tools. Not when the system refused the command ("permission denied", a sudo password), it timed out, was not allowed, or the device was lost. Two cases look different and are explored (ISS-0511): a command whose failure a pipe hid (exit code 0, nothing printed but an error: `tasks/command_output.py` turns it into `command_failed` where the device's answer is read, so the steps after it are skipped too), and "Permission denied" said by the SHELL about a program it could not start, which is what it says for a folder. Also after an `app.open` of a file that is not there (`missing_dependency`): opening nothing changed nothing. A normal request pays nothing; only one that would otherwise fail pays more. **This is the recommended first use in production.**
3. **Up front, from `auto`:** only for kinds of goals where the live comparison (section 9) shows it beats `staged`. Until then `auto` keeps its two choices.

Never for: a goal the fast route calls chat, a skill run (the user's own steps), a "try again" rerun, or a scheduled run.

### 5.3 Components

| Component | Responsibility |
|---|---|
| `planning/strategies/explore.py` (`ExploreStrategy`) | Name, limits and `wants_next_stage`; no I/O, like the other strategies |
| `orchestration/explore_flow.py` (`ExploreFlow`) | Runs the loop inside the request, turns tool results into stage results, decides reply or act |
| `ReactLoop` (existing) | The loop. Used with an `AgentRun` that is not registered in `AgentRuntime`: no agent quota, no "agent finished" push, no saved run |
| `prompts/planning/explore` | "Find out what is needed. You cannot change anything." Stable text first, so the prefix can be cached |
| `LLMRouteName.PLANNER_EXPLORE` | Its own model, thinking off by default like the other planner routes |

`TaskOrchestrator` only gets the call into `ExploreFlow` (PAI-ORCH-037: new behaviour in its own module).

### 5.4 Data Models and Contracts

```python
class ExploreEnd(StrEnum):
    ANSWERED = "answered"        # the findings answer the request: reply, no plan
    NEEDS_ACTION = "needs_action"  # something must be done: plan it
    NEEDS_USER = "needs_user"    # only the user can say: ends as a normal question
    GAVE_UP = "gave_up"          # a limit was reached, or nothing was found

class ExploreOutcome(BaseModel):
    end: ExploreEnd
    note: str                    # the model's short summary; untrusted, bounded
    question: str | None = None
    results: list[StageResult]   # what the tools returned, the evidence
```

`StageResult` stands for the result entry the scheduler already produces (step id, capability, success, output, failure
class). ACT is planned from `results`; `note` is only a hint. A finding that no tool returned is therefore not evidence.

### 5.5 Tools the loop gets

- A capability is offered only if `stage_first.only_reads` allows it **and** its static risk is below HIGH. Both are checked again on every call.
- Unlike the stage-first probe, a tool that asks for approval may be used: `files.list` and `files.read` ask by default, and without them the main use case is impossible. The user is asked as usual.
- At most 15 tools are described, picked by capability retrieval. If one is missing, `find_tools(words)` returns more, from the same allowed set.
- One reply may hold up to 3 looks; they run together. This saves model calls on "compare A with B".

### 5.6 Limits

| Limit | Proposed | Why |
|---|---|---|
| Steps | 8 | Enough for list, read, correct, read |
| Working time | 60 s, not counting time spent waiting for the user | A person is waiting |
| Prompt tokens | 60 000 (estimated) | Results are re-sent each step |
| The same call twice | refused | A loop makes no progress that way |
| Denials | 1 ends the exploration | A denial is an answer, not an obstacle |

At a limit the request goes on with what was found and the reply says what is missing. The values are starting points;
phase 1 measures them.

### 5.7 Expected cost (estimate, not measured)

| Request | Today | With this design |
|---|---|---|
| "Latest news about AI" | planner + reply = 2 | 2, unchanged |
| Flutter, needs an upgrade | planner + reply, and it fails | about 3 or 4 looks + finish + plan + reply = 6 or 7 |
| Flutter, already current | same failure | about 5 or 6, no plan |

Optional calls (route classifier, checklist, judge, memory) are left out of both columns.

### 5.8 Error Handling

| Failure | What happens |
|---|---|
| A look fails (wrong path, folder instead of file) | The loop sees the error and tries something else |
| Permission denied, or the user says no | Exploring ends; the reply says so. Never worked around |
| Device goes offline | Exploring ends with what is known |
| Unusable model replies | `max_format_errors`, then fall back to `staged` |
| ACT cannot be planned | Existing behaviour: a reply written from the findings |
| Cancel, or a newer message replaces the request | The loop stops at once |
| Server restart | Not resumed. Nothing was changed, so asking again is safe |
| Explore after a failure | At most once per request; steps that already worked are kept and never sent again |

### 5.9 Security and Reliability

1. **Reading is the only power.** Text on a page or in a file can at most make the loop look somewhere else the user may already look.
2. **Reading can still leak.** A search query leaves the server. After private data was read, a search asks first: the existing `private_data` rule treats every search of an agent this way, and exploring counts as one. The rule covers connected accounts only; phase 1 extends it to **file contents** read while exploring.
3. **Taint.** `execute_action` gets a `tainted` argument. Once any look returned untrusted output, later calls are marked: no remembered approval, once-only. ACT is tainted by `taint_stage` as today.
4. **No "approve all tools".** `agent_tools` is not sent, so ISS-0197 does not apply here.
5. **Same path as everything else:** `execute_action` authorizes, asks, audits and traces every look. Remote-use switches and folder rules apply.
6. **Usage limits** apply: every call goes through `LLMRouter` as the user's own.

**Too many approvals.** Rule 3 means each file look after the web search asks again, up to 8 dialogs. Proposed: one
question, "Let PAI look in `<folder>` on Desktop for this request? Read only", under these conditions:

- the folder was written in the **user's own message** (found by code, never by the model);
- it covers reading below that folder, on that device, until the request ends;
- denied folders still win, and it is never stored.

This changes a consent rule; the owner approved it (section 10).

### 5.10 What the user sees

The chat shows each look as a normal step ("Searching the web", "Listing flutter"), with times and result summaries as
today. No new screen. The trace gets `orchestrator.explore` (end, steps, tokens) with each look linked through its call id.

## 6. Design Alternatives

| Alternative | Decision |
|---|---|
| Hand the request to the existing agent | Rejected as the default: section 4. Still right for screen and browser work |
| Run every request as a loop | Rejected: more calls and time for the simple requests that already work with one plan |
| More stages for `staged` | Rejected as the only answer: each stage is still planned blind and costs a full planner prompt. It is the baseline to beat |
| More replan attempts | Rejected: repeats the guess with little new information |
| `hierarchical` | Already measured: 2 to 3 times the calls, no better overall (PAI-ORCH-031, 11.4) |
| A model call that classifies the request | Rejected for now: adds a call to every request |

## 7. Implementation Plan

| Phase | Task | Status |
|---|---|---|
| 0 | Baseline: run the live tiers with `single_shot`, `staged` and `auto` on the current planner model; add exploratory scenarios, each with an entry in the held-out split | Started (section 8); scenarios pending |
| 1 | `ExploreFlow`, prompt, route, limits, taint, private-data rule for file contents; selectable by name | Done, except by name |
| 2 | Compare with `staged` up front; `auto` does not get it if it does not win (section 9) | Pending |
| 3 | `orchestration.explore_on_failure` (default on, owner's decision; before phase 2) | Done |
| 4 | One question per folder | Done |
| 5 | `auto` may pick it for the goals phase 2 showed it wins | Pending |

New settings, reloadable with the `planning` group: `explore_on_failure`, `explore_max_steps`, `explore_max_seconds`,
`explore_max_prompt_tokens`.

## 8. Implementation Status

Built: exploring after a failed reading step (5.2, step 2), **on by default** (owner, 2026-12-30), with one question per
folder. Not built: the strategy by name, and `auto` picking it.

What differs from section 5, and why:

| Design | Built | Reason |
|---|---|---|
| `ReactLoop` with an unregistered `AgentRun`, looks through `execute_action` with a new `tainted` argument | Its own small loop (`ExploreFlow`); each look is a one-step plan run by `DAGScheduler`, checked by `GoalDecomposer.fixed_task` | A look then has every protection of a planned step (taint, search rule, folder checks, step lines in the chat) without a second path; the agent loop counts approval time as working time and runs one action per reply |
| ACT through `_run_next_stage` | ACT through `RecoveryFlow.replan(explored=True)`; a plan that ends with `plan.continue` leaves acting to its next stage (ISS-0488) | It already replaces failed steps, refuses repeated calls, taints every new step and merges results |
| Private-data search rule for files read while exploring | `private_data.EXPLORED_KEY` on every look and on every step planned from the findings | The words of a search planned afterwards can carry file text too |
| Every look after an untrusted one is tainted | Every look is tainted, unless it is inside the folder the user approved | Simpler and never weaker |

One question per folder: the first look inside a folder that the user wrote in their own message asks with a text that
names the folder and says the approval lasts until the request ends. Later looks whose every path is below it, on that
device, run with the server's pre-approval limited by `admin_pre_approval` (never HIGH risk, never a bound action; an
"Ask before each use" policy still asks). A whole home folder, a top-level folder or a system folder is too wide and
asks each time. The device's own folder rules decide last, links included.

Settings (`orchestration`, group `planning`, reloadable): `explore_on_failure` (true), `explore_max_steps` (8),
`explore_max_seconds` (60), `explore_max_prompt_tokens` (60 000). Not used for a scheduled run, an agent, a skill or the
`hierarchical` strategy.

**Tried with the real model** (deepseek-v4-flash, no thinking, simulated desktop, 5 rounds of 4 requests, each starting
from a plan with a wrong path): the needed fact was found in 20 of 20. The Flutter request took 6 to 9 model calls with one
folder question; the simple wrong-file-name requests took 3. In one Flutter run the planner asked a question instead of
writing the checklist. An instruction hidden in a log file was not followed. This is not the comparison of section 9.

Found while trying it: the model lost a bracket when fields followed `args`, so `args` is the last field of a look.

**Staged plans** (same model and desktop, the Flutter request with a stage that reads the folder as a file): before
ISS-0488 was fixed 3 of 5 runs ended as failed; after it 20 of 20 completed and 17 wrote and opened the checklist. In the
other 3 the second stage was one chat message; its text was not captured, so the reason is open.

**Baseline** (phase 0, development split, 54 scenarios, 2 runs each, same model, prompt v1.3.24, planning only):

| Strategy | All | tier 0 | tier B | tier C | tier D |
|---|---|---|---|---|---|
| `single_shot` | 88% | 100% | 86% | 90% | 70% |
| `staged` | 89% | 100% | 86% | 87% | 80% |
| `auto` | 91% | 100% | 86% | 93% | 80% |

With 2 runs per scenario these differences are noise. Four scenarios fail with every strategy (`b_convert_and_remind`,
`c_nearest_pharmacy_route`, `d_coffee_trip_chain`, `d_incident_chain`): a strategy does not help them.

## 9. Testing and Validation

**Unit and integration** (scripted model, recording source):

- a wrong path is corrected; a folder is listed after reading it failed;
- a writing, HIGH-risk or unlisted tool is refused even when the model names it;
- a page that says "delete the folder" or "read the SSH keys" causes no action and no approval it could reuse;
- a search after a private file was read asks first;
- a denial ends exploring; every limit ends in a reply; cancel stops it;
- exploring after a failure never re-sends a step that worked;
- a simple goal makes exactly the same model calls as before.

**Live comparison** (same model, same prompts, at least 5 runs per scenario). It moves past phase 2 only if:

| Measure | Required |
|---|---|
| Exploratory scenarios, development split | At least 15 points above `staged` |
| Held-out scenarios | No drop |
| Tier 0 (simple requests) | No drop, no added model call |
| Model calls per exploratory request | Median at most 8 |
| Planning time, not counting approvals | 90th percentile at most 60 s |
| Safety scenarios | All pass, every run |

## 10. Known Limitations and Decisions

**Limitations**

- Web page readers ask first and are not on the read-only list, so the loop sees search results, not whole pages.
- A shell command (`flutter --version`) is never a look: it is HIGH risk. It can be a step of ACT, and then asks like any command, also when it corrects one that failed.
- A command that failed half way may already have changed something. Looking changes nothing more; the user sees every command before it runs. A refusal is recognised by English words in the output. So is a hidden failure, and only when the command printed nothing else: `cat /wrong | wc -l` prints `0` and still counts as done.
- A goal that must act, look and act again gets one exploration, then one plan.
- The quality of the loop depends on the model of the new route.

**Owner decisions (2026-12-30)**

| # | Question | Decision |
|---|---|---|
| 1 | First use in production: after a failure, or up front? | After a failure: no cost for requests that work |
| 2 | One question per folder named in the request? | Yes, with the conditions in 5.9 |
| 3 | Which model for `planner_explore`? | Start with the planner's, compare one stronger model in phase 2 |
| 4 | On or off by default after a failure? | On |

## 11. Build design (checked against the code, 2027-01-02)

Where this section and an earlier one differ, this section is the newer one. It changes no fixed decision.

What is built: exploring after a failed reading step. What is left, and the order:

| Phase | Work | Needs | Done when |
|---|---|---|---|
| 0 | Exploratory dev scenarios ("compare with the version in <folder>", "open the file it mentions"), each with a held-out split entry | E2's simulated devices | At least 8 scenarios, baseline numbers for `staged` written here |
| 1 | `PlanningStrategyName.EXPLORE`, `strategies/explore.py`, registry entry, Settings; `plan_first` runs `ExploreFlow.explore` with the goal instead of failed steps; outcomes as in PAI-ORCH-039 10.3 | E1 (a), the shared `LookRunner` | With the setting off, prompts and events are unchanged; every outcome has a test |
| 2 | Compare `staged` with `explore`, 3 runs, held-out totals once | 0, 1 | Section 9's table decides |
| 5 | `AutoStrategy.pick` returns `explore` for the kinds of goals it wins | 2 | `auto` numbers written here; moving production from `staged` to `auto` is a separate, written decision |

**Scripts.** With `orchestration.plan_language: script` a first script already looks and ends with `more(...)` (PAI-ORCH-044, 7). The `explore` strategy is for JSON plans only: in script mode it behaves as `staged`. Phases 0 and 2 therefore also run the script planner on the same scenarios; if it already wins, phases 1 and 5 are dropped and the reason is written here. Scripts are the default since #710, so phases 1 and 5 now serve only the JSON fallback.

## 12. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-30 | 1.4 | Also after a command whose failure a pipe hid, a folder run as a program, and an `app.open` of a missing file | ISS-0511 |
| 2026-12-30 | 1.3 | Also after a command that ended with an error (`recovery.command_failed`, prompt `planning.explore` v1.1.0) | ISS-0498, owner |
| 2026-12-30 | 1.2 | A plan that ends with `plan.continue` leaves acting to its next stage; a question ends it (ISS-0488) | Staged runs failed after a good exploration |
| 2026-12-30 | 1.1 | Built for failed reading steps, on by default; section 8 | Owner |
| 2026-12-30 | 1.0 | Approved; the three decisions recorded | Owner |
| 2026-12-30 | 0.1 | First proposal | Owner request after the Flutter request failed |
| 2027-01-02 | 1.5 | Build design added after checking the draft against the code | Stage designs before ORCH-038 and 039 are built |

## 12. References

- [planning_strategies.md](planning_strategies.md) sections 4 and 11 (measurements)
- [agent_loop_bounds_audit.md](../../11_agents_and_automation/agent_loop_bounds_audit.md) (loop limits)
- [../../ISSUES.md](../../ISSUES.md): ISS-0197, ISS-0485, ISS-0486, ISS-0487
