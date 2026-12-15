# Goal Checks: Requirement Checklist, Outcome Check, Retry Without Replanning

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-035 |
| Title | Check a plan against what the user asked before it runs, check the result against it after it ran, and make "try again" rerun the same plan when the plan was not the problem |
| Module | [01 Orchestration](../README.md) |
| Status | Draft (for owner review) |
| Implementation status | Not started |
| Created / Updated | 2026-12-15 / 2026-12-15 |
| Version | 0.1 |
| Related | [plan_checks.md](plan_checks.md) (PAI-ORCH-017, the verifier), [data_dependent_plans.md](data_dependent_plans.md) (PAI-ORCH-034), [staged_planning.md](staged_planning.md) (PAI-ORCH-018), [replan_on_failure.md](replan_on_failure.md) (PAI-ORCH-022), [plan_persistence.md](../execution_engine/plan_persistence.md) (PAI-ORCH-020, resume), [planning_strategies.md](planning_strategies.md) (targets and budget, 11.5), [task_references_design.md](task_references_design.md) (taint) |
| Implementation references (where it lands) | new `pai/planning/requirements.py`, `planning/coverage.py`, `planning/planner.py` (`create_plan`), new `pai/orchestration/outcome_check.py`, `orchestration/orchestrator.py` (`_execute_plan`, reply composition), `pai/tasks/failure.py` (`FailureClass`), new `pai/orchestration/retry_request.py`, `orchestration/fast_route.py`, `TaskOrchestrator.prepare_resume` / `run_resume`, `prompts/chat/reply`, new prompt `prompts/planning/requirements` |

## 2. Problem Statement

What checks a plan against the user's goal today:

| Stage | What is checked | What is NOT checked |
|---|---|---|
| Before running | The verifier (PAI-ORCH-017): capabilities exist, parameters match their schemas, `$ref`s are allowed and typed, safety rules (grounded destructive targets and content, device kinds, bound parameters). `coverage_issues` (`planning/coverage.py`): a narrow, code-only rule set that catches a missing KIND of step when the goal's wording is unmistakable ("save it to a file" with no write step) | Whether the plan does every part of the goal, in the meaning the user intended: wrong item picked ("latest" read as alphabetical), a sub-request dropped ("and tell me how big it is"), the wrong target, steps in an order that cannot work |
| After running | A failed step is retried when its failure is transient (`FailureClass`, manifest `retryable`); with `orchestrator.replan_on_failure` (off by default) a step that failed because of its own input is re-planned (PAI-ORCH-022). The reply prompt (`chat.reply`) forbids claiming a change no step performed | Whether the steps that COMPLETED achieved the goal. An empty file, the wrong file read, a note saved with a placeholder body, a search that returned nothing: every step reports `completed` and the request is reported as done |

And what "try again" does: it is a new chat request. The planner sees the recent chat history (and, with capability retrieval, the previous plan's capabilities) and plans from scratch. The previous plan is not reused. When the failure was a device or tool problem (timeout, device offline, rate limit) and the plan was correct:

- another planner call is paid (3 to 6 s on the local model, more on long plans);
- the new plan may differ from the correct one (the model is stochastic, and the live tiers show wording-sensitive scenarios: #419);
- steps that already succeeded run again; for a step with a side effect (a note created, a message sent, a file written) that is a duplicate.

The task view's Retry (`POST /tasks/{id}/retry`) reruns one failed runtime task with the same parameters; it is a different path and is not what a user typing "try again" reaches.

## 3. Goals and Non-Goals

### Goals

- G1. Before a plan runs, every part of the user's request is named as a requirement and mapped to at least one step; an unmapped requirement is fed back to the planner as a specific gap, never silently accepted.
- G2. After a plan ran, each requirement is checked against the evidence (step outputs), in code first; the reply says plainly which requirements were met, which were not, and why. A request is never reported as done when a requirement is not met.
- G3. "Try again" after a failure that was not the plan's fault reruns the SAME plan: only the steps that failed or did not run, with the outputs of completed steps carried over, no planner call. After a failure that was the plan's fault, or when the user changed the request, it plans again.
- G4. Within the budget of `planning_strategies.md` 11.5: no extra model call for a single-requirement goal; at most one small call each for G1 and G2 on a multi-part goal; none for G3.
- G5. Safety unchanged: authorization, confirmation and taint apply to every rerun step as to a new request; a check never runs, approves or repeats anything by itself.

### Non-Goals

- Automatic correction after the outcome check (re-running or re-planning without the user). The outcome check reports; the user decides ("try again", or a new request). An automatic fix loop is a later decision (section 9).
- Judging quality ("is this a good summary?"). The outcome check judges whether a requirement was performed on the right thing, not how well.
- Replacing the verifier or `coverage_issues`; both stay and run first.
- Retrying a request of another user, or a request older than the session's last failed one (section 4.3).

## 4. Design

### 4.1 Requirement checklist (before running)

**What a requirement is.** One thing the user asked for, as a typed record (`pai/planning/requirements.py`):

```python
class RequirementKind(StrEnum):
    FIND = "find"          # locate / select something ("the newest PDF")
    READ = "read"          # obtain content or a value ("its size", "the page")
    TRANSFORM = "transform"  # compute or compose from results ("hash it", "summarize")
    CHANGE = "change"      # a side effect ("save", "send", "delete", "create a note")
    TELL = "tell"          # an answer shown to the user

class Requirement(BaseModel):
    id: str                       # "r1", "r2", ...
    kind: RequirementKind
    text: str                     # short, in the user's words ("save the hash to my notes")
    target: str | None = None     # the object it applies to, if the user named one ("notes", "report.pdf")
    depends_on: list[str] = []    # "r2" needs what "r1" found
```

**Where it comes from.** Two sources, cheapest first:

1. Code (no model): a goal with ONE action verb and no conjunction ("what time is it in Tokyo", "list my devices") is one requirement; the checklist is derived from the plan itself and no call is made. The rule is deliberately conservative: any `and` / `then` / comma-separated clause list, or two action verbs, means "multi-part".
2. A small model call (route `chat`, the fast model; prompt `planning/requirements`, JSON schema constrained where the provider supports it) for multi-part goals, made IN PARALLEL with the planner call so it adds no latency on the critical path. The goal is the only input besides the conversation's last user turns (needed for "do the same for the other folder"); no tool output, no memory content, so nothing untrusted can shape the checklist. Hard timeout (default 4 s); on timeout, error or unparsable output the checklist is skipped and the plan goes on exactly as today (the trace says `requirements: skipped:<reason>`).

**Mapping requirements to steps (code).** The planner's plan gains an optional `covers: ["r1", "r3"]` on each step (the planner prompt shows the checklist when there is one and asks for it; the field is ignored when no checklist exists). Code then checks:

- every requirement is covered by at least one step whose capability can do that kind: `CHANGE` needs a step with a side effect (manifest risk above LOW or a known writer), `TELL` is covered by `chat.reply`, `FIND` by a reader or `data.select`, and so on (a fixed table, `REQUIREMENT_CAPABILITY_KINDS`, built from manifest metadata, not from capability names);
- a step that covers a requirement with `depends_on` actually depends (directly or through `$ref`) on a step covering the requirement it depends on;
- a `target` the user named appears in the covering step's parameters (case-folded; for files, the basename) when the capability has a parameter of that role.

A failure is an issue in the verifier's list (`requirement_uncovered: r2 "save the hash to my notes": no step saves anything`), so the planner gets ONE specific correction through the existing replan loop (`MAX_REPLANS`). If the corrected plan still does not cover it, the plan runs as planned and the uncovered requirement is carried to the outcome check, which reports it as not done. A plan is never blocked by the checklist alone: a wrong checklist must not stop a correct plan, so the cost of a checklist mistake is at most one extra planner call and a "not done" line the user can see is wrong.

**Staged plans.** A plan ending in `plan.continue` is checked only for the requirements it claims to cover; the rest are checked against the next stage. The checklist is made once per request and carried across stages (it is part of the request context, like `stage_results`).

### 4.2 Outcome check (after running)

Runs after the last stage, before the reply is composed, on the checklist (or, without one, on the plan's own steps as implicit requirements).

**Evidence first, in code** (`pai/orchestration/outcome_check.py`). For each requirement, the covering steps' status and outputs decide when they can:

| Situation | Verdict |
|---|---|
| A covering step failed, was denied, cancelled or skipped | `not_done` with the step's failure class and message |
| No covering step (uncovered after the replan) | `not_done: not_planned` |
| `CHANGE` step completed and its output declares the effect (an id, a path, `written` bytes > 0, `created: true`, ...: read through the capability's `outputSchema`, PAI-ORCH-034 section 4.7) | `done` |
| `CHANGE` step completed with an empty or zero effect (0 bytes written, empty body, `created: false`) | `not_done: empty_effect` |
| `FIND` / `READ` step completed with an empty result (no items, empty text) | `done_empty` (performed; nothing was found): reported as such, never as success with content |
| `data.select` with `skipped` / `truncated` reported | `done` with the note carried to the reply |
| Anything else completed | `unchecked` |

**Model judge, only for `unchecked` requirements of a multi-part goal**, and only when `orchestration.outcome_check_judge` is on (default off until measured). One small call on the `chat` route with the checklist and the BOUNDED, sanitized, boundary-wrapped step outputs (`pai.llm.guarded_call.ask_about_untrusted`; outputs are untrusted data, never instructions). It may answer only `done`, `not_done` or `unsure` per requirement, with a one-line reason from a closed set of reason codes plus a short quote. `unsure` and any failure of the call keep `unchecked`, which the reply words neutrally. The judge cannot mark a requirement `done` that code marked `not_done`.

**What the user sees.** The reply prompt (`chat.reply`, next version) receives the verdicts as a data block and must: state each `not_done` requirement and its reason in plain words, state `done_empty` as "nothing found", never present an unmet requirement as done. The checklist and verdicts are stored on the request (`plan.metadata["requirements"]`, `["outcome"]`) and in the trace (span `orchestrator.outcome_check`: verdicts, `by: code|judge`, judge latency and cost), so the admin Traces view and the causal analysis (`/why`) can show them. `plan.completed` gains `goal_met: true | false | unknown`.

The outcome check never re-runs, re-plans or approves anything. It changes only what the reply says and what is recorded.

### 4.3 "Try again" (retry without replanning)

**Recognising it.** `FastRouter` (or the rules before it) classifies a short message whose only content is a retry ("try again", "retry", "do it again", "again please", their equivalents in the supported languages) as `RETRY`, in code, no model call. Anything more than that ("try again with the other folder", "try again but send it to Ravi") is NOT a retry: it is a new request and is planned normally with the history, as today.

**What can be retried.** The newest request in the same chat session, by the same user, whose plan ended `failed` or with a `not_done` requirement, and that is not older than `orchestration.retry_window_minutes` (default 60). Otherwise "try again" is a new request planned from the history, as today (the planner already sees the conversation).

**Deciding: rerun or replan** (code, from the stored failure classes of the failed steps, `pai/tasks/failure.py`):

| Failed steps' classes | Decision |
|---|---|
| All in `TRANSIENT`, `NETWORK`, `RATE_LIMIT`, `EXTERNAL_SERVICE`, `EXECUTOR_UNAVAILABLE`, `DEVICE_LOST`, `RESOURCE_EXHAUSTED` | **Rerun the same plan** |
| Any `TIMEOUT` | Rerun, but a timed-out step whose capability is not `retryable` (its outcome is unknown, it may have run) is shown to the user and asked first, like the `INTERRUPTED_NOT_RETRYABLE` case of resume |
| Any `INVALID_INPUT`, `MISSING_DEPENDENCY`, `VERIFICATION_FAILED`, `PLAN_ERROR`, or a `not_done` requirement from the outcome check | **Plan again** (the plan was the problem), with the previous failure as a `stage_results`-style DATA block, the same mechanism as replan on failure (PAI-ORCH-022) |
| Any `PERMISSION` | **Neither**: the reply says which step was denied and that trying again will ask again; the plan is rerun only if the user says so, and the denied step goes through authorization and the dialog again (a denial is never worked around) |
| `UNKNOWN` | Plan again |

**Rerunning reuses resume** (PAI-ORCH-020 section "resume"): the failed plan becomes version N+1 of the same goal (`kind: retry`, `parent_plan_id`), outputs of COMPLETED steps are carried over from `task_attempts` (`prior_outputs`), and only the failed and not-run steps run, under a fresh request id with `pre_approved=False`, so every step that runs goes through authorization, the confirmation dialog and taint exactly like a new request. A completed side-effect step is never re-sent. Steps an earlier run still owns are joined, not re-sent (ISS-0269 rule). The trace has `orchestrator.retry` (`decision: rerun|replan|denied`, `reason`, `parent_plan_id`).

**Devices.** A step that failed with `DEVICE_LOST` or `EXECUTOR_UNAVAILABLE` is re-routed by the normal device selection on rerun (the same capability on another of the user's capable devices) unless the user named the device, in which case it waits for that device or fails again with the same reason.

## 5. Safety and Security

| Concern | Rule |
|---|---|
| A checklist written by a model shaping the plan | Its only input is the user's own words; it can add at most one correction request; it cannot add capabilities, parameters or approvals; a wrong checklist costs a planner call, never a blocked or a changed action |
| Tool output steering the outcome check | Outputs reach the judge only through `ask_about_untrusted` (bounded, sanitized, boundary-escaped); the judge's answer is a closed enum per requirement; it cannot override a code verdict of `not_done`, and its verdict only changes reply wording |
| Rerun repeating a side effect | Completed steps are never re-sent (outputs carried over); a timed-out non-retryable step is asked about first; joined, not re-sent, when still owned |
| Rerun skipping a confirmation | Fresh request id, `pre_approved=False`: every step that runs asks as a new request would; remembered grants apply as they do to any request; tainted inputs (carried outputs from untrusted tasks) still force once-only approval |
| Working around a denial | A `PERMISSION` failure is never rerun or replanned automatically |
| Retrying someone else's request | Same user, same chat session, newest failed request only |
| Privacy | Verdicts and quotes are stored on the user's own request and trace only; judge quotes are cut to 200 characters |

## 6. Testing

- Offline, `tests/planning/test_requirements.py`: single-part detection (and its conservative failures), checklist parsing and refusal of anything outside the schema, timeout/garbage = skipped, mapping (`covers`, kinds table, `depends_on`, named targets), one correction then carry, staged plans.
- Offline, `tests/orchestration/test_outcome_check.py`: every row of the evidence table, judge off/on with a fake model, judge cannot flip `not_done`, reply data block, `goal_met` on `plan.completed`.
- Offline, `tests/orchestration/test_retry_request.py`: recognition (exact retry phrases vs "try again with ..."), every row of the decision table, rerun carries outputs and never re-sends a completed step, rerun steps ask for confirmation again, denied step not rerun, retry window, other user's request refused.
- Prompt tests for the new `planning/requirements` prompt, the planner prompt's `covers` field and the reply prompt's verdict block.
- Live (local model only, small): a set of multi-part scenarios in `tests/planning/live/tiers` where the plan is valid but incomplete or picks the wrong item, measured before and after G1; dev/held-out split as in #419. No hosted-model benchmark is needed to ship.

## 7. Implementation Plan

| Phase | Content | Depends on | Status |
|---|---|---|---|
| A | Outcome check, code evidence only (4.2 without the judge), reply wording, `goal_met`, trace | PAI-ORCH-034 phase 5 (output contracts) | Not Started |
| B | "Try again" (4.3): recognition, decision table, rerun through resume | A (uses `not_done`) | Not Started |
| C | Requirement checklist (4.1): single-part rule, parallel small call, `covers`, mapping checks, carried to A | A | Not Started |
| D | Outcome judge behind `outcome_check_judge`, measured on the local model | A, C | Not Started |

A comes first because it is pure code, cheap, and removes the worst user-facing failure (a request reported done that was not). B reuses existing resume machinery. C and D add model calls and are measured before they are switched on.

## 8. Known Limitations

- The code evidence table can only judge what output contracts declare; capabilities without an `outputSchema` stay `unchecked` until their contracts exist (PAI-ORCH-034 4.7, ISS-0339 for the native plugins).
- The single-part rule is language- and wording-dependent; when in doubt it treats a goal as multi-part, which costs a small call, never correctness.
- A checklist can be wrong in the same way the planner is (both read the same goal); mapping catches disagreement between them, not a shared misreading.
- A rerun after `DEVICE_LOST` on a device the user named waits for that device; it does not offer another one by itself.

## 9. Open Decisions (for the owner)

1. Should a `not_done` requirement ever trigger an automatic second attempt (within the request) instead of only a report? This design says no.
2. Should "try again" after a `PERMISSION` denial rerun the plan directly (asking again for the denied step), or only explain? This design explains and waits for an explicit "yes, ask me again".
3. Retry window default (60 minutes) and whether a retry may cross chat sessions.

## 10. Change History

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-15 | Draft: requirement checklist, outcome check, retry without replanning |
