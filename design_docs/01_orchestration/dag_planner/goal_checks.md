# Goal Checks: Requirement Checklist, Outcome Check, Retry Without Replanning

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-035 |
| Title | Check a plan against what the user asked before it runs, check the result against it after it ran, and make "try again" rerun the same plan when the plan was not the problem |
| Module | [01 Orchestration](../README.md) |
| Status | Approved (owner, 2026-12-15, with the section 9 defaults) |
| Implementation status | Phases A and B built (2026-12-15, section 10): the outcome check (code evidence, on by default: `orchestration.outcome_check`) and "try again" that reruns the same plan (`orchestration.retry_without_replan`, off by default). Phases C (requirement checklist) and D (model judge) not started |
| Created / Updated | 2026-12-15 / 2027-01-02 |
| Version | 0.5 |
| Related | [plan_checks.md](plan_checks.md) (PAI-ORCH-017, the verifier), [data_dependent_plans.md](data_dependent_plans.md) (PAI-ORCH-034), [staged_planning.md](staged_planning.md) (PAI-ORCH-018), [replan_on_failure.md](replan_on_failure.md) (PAI-ORCH-022), [plan_persistence.md](../execution_engine/plan_persistence.md) (PAI-ORCH-020, resume), [planning_strategies.md](planning_strategies.md) (targets and budget, 11.5), [task_references_design.md](task_references_design.md) (taint) |
| Implementation references (where it lands) | new `pai/planning/requirements.py`, `planning/coverage.py`, `planning/planner.py` (`create_plan`), new `pai/orchestration/outcome_check.py`, `orchestration/orchestrator.py` (`_execute_plan`, reply composition), `pai/tasks/failure.py` (`FailureClass`), new `pai/orchestration/retry_request.py`, `orchestration/fast_route.py`, `TaskOrchestrator.prepare_resume` / `run_resume`, `prompts/chat/reply`, new prompt `prompts/planning/requirements` |

## 2. Problem Statement

What checks a plan against the user's goal today:

| Stage | What is checked | What is NOT checked |
|---|---|---|
| Before running | The verifier (PAI-ORCH-017): capabilities exist, parameters match their schemas, `$ref`s are allowed and typed, safety rules (grounded destructive targets and content, device kinds, bound parameters). `coverage_issues` (`planning/coverage.py`): a narrow, code-only rule set that catches a missing KIND of step when the goal's wording is unmistakable ("save it to a file" with no write step) | Whether the plan does every part of the goal, in the meaning the user intended: wrong item picked ("latest" read as alphabetical), a sub-request dropped ("and tell me how big it is"), the wrong target, steps in an order that cannot work |
| After running | A failed step is retried when its failure is transient (`FailureClass`, manifest `retryable`); with `orchestration.replan_on_failure` (on by default since 2027-01-02) a step that failed because of its own input is re-planned (PAI-ORCH-022). The reply prompt (`chat.reply`) forbids claiming a change no step performed | Whether the steps that COMPLETED achieved the goal. An empty file, the wrong file read, a note saved with a placeholder body, a search that returned nothing: every step reports `completed` and the request is reported as done |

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
| A | Outcome check, code evidence only (4.2 without the judge), reply wording, `goal_met`, trace | PAI-ORCH-034 phase 5 (output contracts) | Done 2026-12-15 (section 10.1) |
| B | "Try again" (4.3): recognition, decision table, rerun through resume | A (uses `not_done`) | Done 2026-12-15, off by default (section 10.2) |
| C | Requirement checklist (4.1): single-part rule, parallel small call, `covers`, mapping checks, carried to A | A | Done 2026-12-20, off by default (section 12) |
| D | Outcome judge behind `outcome_check_judge`, measured on the local model | A, C | Done 2026-12-20, off by default (section 12) |
| E | Plan check by a model (`plan_check_llm`): closed problem codes, code-worded corrections (added 2026-12-20, section 12) | C | Done 2026-12-20, off by default |

A comes first because it is pure code, cheap, and removes the worst user-facing failure (a request reported done that was not). B reuses existing resume machinery. C and D add model calls and are measured before they are switched on.

## 8. Known Limitations

- The code evidence table can only judge what output contracts declare; capabilities without an `outputSchema` stay `unchecked` until their contracts exist (PAI-ORCH-034 4.7, ISS-0339 for the native plugins).
- The single-part rule is language- and wording-dependent; when in doubt it treats a goal as multi-part, which costs a small call, never correctness.
- A checklist can be wrong in the same way the planner is (both read the same goal); mapping catches disagreement between them, not a shared misreading.
- A rerun after `DEVICE_LOST` on a device the user named waits for that device; it does not offer another one by itself.
- As built (section 10): without a checklist (phase C) every tool step is its own requirement, so most successful requests are `goal_met: unknown` (a step whose contract declares no effect or content field stays `unchecked`); `goal_met: false` does not change the request's `status` (a completed plan whose write wrote 0 bytes is still `completed`, with `goal_met: false`).
- As built: only a single-stage plan is rerun; a staged request, a replacement plan (PAI-ORCH-022) or a hierarchical outline is planned again. Retry phrases are English only. The offer that waits for "yes" is in memory (lost on restart: "try again" then explains again).

- Bugfix ISS-0391 (2026-12-20): a read step's emptiness is judged from its content lists only; diagnostic lists (`NOTE_LIST_FIELDS`, today `missing_fields`) are ignored. A new capability that returns a diagnostic list next to its content must add the field name there.

## 9. Open Decisions (for the owner)

1. Should a `not_done` requirement ever trigger an automatic second attempt (within the request) instead of only a report? This design says no. **Decided 2026-12-15 (owner): no; it is only reported.**
2. Should "try again" after a `PERMISSION` denial rerun the plan directly (asking again for the denied step), or only explain? This design explains and waits for an explicit "yes, ask me again". **Decided 2026-12-15 (owner): explain and wait for an explicit yes.**
3. Retry window default (60 minutes) and whether a retry may cross chat sessions. **Decided 2026-12-15 (owner): 60 minutes (`orchestration.retry_window_minutes`), within one chat session only.**

## 10. As Built (phases A and B, 2026-12-15)

### 10.1 Outcome check (phase A)

- Code: `pai/orchestration/outcome_check.py` (pure), `pai/planning/requirements.py` (`RequirementKind`, `Requirement`; phase C fills the checklist), wiring in `TaskOrchestrator._execute_plan_body` (Phase 1c, after the replan phase and before the reply) and `outcome_flow.py` (`OutcomeFlow.check`).
- When: after the LAST stage only (a stage that will be continued, or a wave of a hierarchical outline, is not checked) and never for a plan that asks a question (`chat.ask`). Without a checklist every tool step with a result is an implicit requirement (`s<stage>_<id>` for later stages); `chat.*`, `plan.continue` and the `plan.replan` note are not.
- Contracts: the declared result shape from `CapabilityRouter.describe_capabilities_with_schema` (manifest `outputSchema`, built-in `output=`, the common shape when several plugins offer the id) and a manifest's `sideEffects` when one declares it. A device envelope (`{"ok", "data"}`) is unwrapped as references do. A field counts only when the declared shape has it WITH that type.
- Evidence table as implemented (first match wins):

| Situation | Verdict |
|---|---|
| status `skipped` / `cancelled` | `not_done` (`skipped` / `cancelled`) |
| failed (`success: false` or status `failed`): class `permission` | `not_done: denied` (with the class) |
| failed, any other class | `not_done: failed` (with the class) |
| completed, but the output (or its envelope) says `ok: false` | `not_done: reported_failure` |
| CHANGE step (`sideEffects` reversible / irreversible, an effect field declared, or PAI's own table of effects `security/risk/effects.py` says that it changes something): integer `bytes_written` / `written` / `notes_changed` > 0, boolean `created` / `saved` / `sent` / `deleted` / `written` / `updated` true, else a non-empty string `id` / `path` / `doc_id` / `note_id` / `artifact_id` / `name` | `done` |
| CHANGE step with that count 0 or that flag false | `not_done: empty_effect` (note `bytes_written = 0`) |
| READ / FIND step: every declared array present is empty; `tags` and `links` do not count when the result has a text of its own (else every declared `content` / `text` / `body` / `summary` / `answer` is blank; or a declared string / array result is empty) | `done_empty` |
| `data.select` (FIND) with a non-empty selection | `done`, with `skipped = N` / `truncated = true` / `dropped = N` kept as the note |
| anything else completed | `unchecked` |

  With a checklist (phase C) a requirement covered by several steps is `not_done` if any is, else `done_empty` if any is, else `done` if all are, else `unchecked`; uncovered = `not_done: not_planned`.
- `goal_met`: `false` if any requirement is `not_done`; `unknown` if nothing was checked or anything is `unchecked`; else `true`. It is on the request result and the `plan.completed` / `plan.failed` payload (`"true" | "false" | "unknown"`), with the verdicts in `result["outcome_check"]`.
- Reply: `chat.reply` v1.8.0 adds `outcome_block` and a GOAL CHECK rule. The block holds one line per `not_done` (with a fixed phrase per reason, the failure class, the numeric note) and per `done_empty` ("NOTHING FOUND"); it is built from step ids, capability ids, closed codes and numbers only, and boundary tokens are escaped anyway. It is EMPTY when nothing is `not_done` or `done_empty`, and the prompt then renders byte-identical to v1.7.0 (test). The planner's pre-written answer (`chat.reply` `answer`, said without a model call) is no longer used when the block is not empty: it was written before the steps ran.
- Since 2027-01-02 (PAI-ORCH-047, step 4, `chat.reply` v1.9.0) a requirement whose result is not everything gives the line `ONLY A PART: 20 of 134`, so the reply gives the number that exist. `chat.reply` v1.10.0 and a script that reads part of a file give "the first 250 KB of 12.4 MB" or "the start of 3 of 3 files", and a loop's rounds are looked at one by one (ISS-0557). It does not change the verdict or `goal_met`.
- Recorded: `plan.metadata["outcome"]` (`goal_met`, verdicts), span `orchestrator.outcome_check` (`by: code`, `implicit`, `goal_met`, `verdicts`, `not_done`), the plan record's `outcome` (`goal_met`, `not_done` reasons, and `failure_classes` step -> class for every plan that had a failed step, whatever the switch: phase B decides from it). Outputs are never copied into the trace by the check.
- Default ON (`orchestration.outcome_check: true`): it is code only (no model call; the one extra read is the capability list the reply step reads anyway), it never runs, re-plans or approves anything, and the reply prompt is unchanged unless a step was not done or found nothing, which is exactly the case where the old reply could claim success. Off restores the old behaviour exactly (test).
- Tests: `tests/orchestration/test_outcome_check.py` (every evidence row, goal_met, the block, failure classes, wiring: reply block, pre-written answer not used, `plan.completed` payload, plan record, switch off, questions not checked, nothing re-run), `tests/prompts/test_chat_reply_prompt.py` (v1.8.0 = v1.7.0 without lines; the boundary-wrapped GOAL CHECK).

### 10.2 "Try again" (phase B)

- Code: `pai/orchestration/retry_request.py` (pure: recognition, target, decision table, explanation, the yes offer), `pai/orchestration/retry_flow.py` (`RetryFlow.turn`), `resume_flow.carried_state` (shared with a resume), `PlanRepository.claim_failed`. Switch `orchestration.retry_without_replan` (default off), window `orchestration.retry_window_minutes` (60).
- Recognition, in code before the fast router: the whole message (punctuation and case ignored, `please` / `can you` / `could you` / `ok` around it allowed, at most 40 characters) is one of "try again", "try it/that again", "retry (it/that)", "do it/that again", "again", "one more time", "redo (it)", "run it again", "go again". Anything more ("try again with my laptop") is a new request planned as today (test).
- Target: the user's own plan records (`list_recent`), newest first; in the SAME chat session; turns whose plan has only `chat.*` steps (conversation, or a retry explanation) are skipped. The newest acting plan must have ended `failed` or with `goal_met: "false"`, not be running, and have ended at most the window ago; a newer success means "try again" is an ordinary message.
- Decision table as implemented (`decide`, failure classes from the plan record's `outcome.failure_classes`):

| Failed steps' classes (and outcome) | Decision |
|---|---|
| any `permission` (whatever else failed) | `denied`: a code-written reply names the step's capability, says trying again asks again and nothing is approved in advance, and waits for an explicit yes |
| any `invalid_input` / `missing_dependency` / `verification_failed` / `plan_error` / `unknown` (or an unrecognised class) | `replan` (`plan_failure` / `unknown_failure`) |
| a `not_done` reason `empty_effect` / `reported_failure` / `not_planned` | `replan` (`not_done`) |
| any `timeout` of a step that is not safe to repeat (its spec `retryable: false`, a capability a manifest declares `irreversible` or `security/risk/effects.py` does not call safe to repeat, or a built-in that asks first) | `ask_first`: explain (it may already have happened), wait for an explicit yes |
| otherwise all transient / network / rate_limit / external_service / executor_unavailable / device_lost / resource_exhausted, or a safe `timeout` | `rerun` (`not_the_plan` / `timeout_safe`) |
| failed but no class recorded (an older record) | `replan` |

- The explicit yes: after a `denied` / `ask_first` explanation the next message of that session consumes the offer; only "yes", "yes please", "go ahead", "yes go ahead", "ok go ahead", "yes ask me again", "yes try (it) again", "yes run it again", "yes do it again", "yes retry" rerun it (still only while it is `failed`); any other message drops the offer and is planned as usual. Offers are in memory, per (user, session), and expire with the window.
- Rerun (resume machinery, PAI-ORCH-020): only a single-stage plan (every record of the goal stage 1 and `initial` / `resume` / `retry`, no `plan.continue` marker, no outline); otherwise, or without an attempt store, it is planned again (`not_rerunnable`). `claim_failed` moves the failed plan to `superseded` atomically (two retries cannot both run it), the new plan is version N+1 of the same goal (`kind: retry`, `parent_plan_id`, `retry_reason`), the outputs of completed steps come from `task_attempts` (`prior_outputs`: a completed side-effect step is never sent again), steps an earlier run still owns are joined (`adopted_tasks`, ISS-0269), and it runs under the "try again" message's own fresh request id with `pre_approved=False`: every step that runs is authorized and confirmed as a new request (tainted carried outputs still force once-only approval). No planner call. The reply is composed for the original goal. Result: `retry_of`, `reused`, `adopted`.
- Plan again: the stored goal plus a code-built note of what happened (capability ids, failure classes, not-done codes; never tool output) through the same text the correction of a failed run uses (`pending_question.resume_goal`); the old plan is not claimed.
- Trace: span `orchestrator.retry` (`said_yes`, `decision`, `reason`, `parent_plan_id`, `steps`, and for a rerun `plan_id`, `reused`, `adopted`); `orchestrator.route` has `how: retry`; the planner span has `retry: <decision>`.
- Tests: `tests/orchestration/test_retry_request.py` (recognition, every decision row, target rules, single-stage rule, and whole requests against the real plan and attempt stores and the real DAG scheduler: only the failed step is sent, under the new request id and not pre-approved, the old plan superseded and the new one `retry` version 2; denied and ask-first explained and rerun only after yes; another message drops the offer; a plan failure and a goal not met are planned again with the note; "try again with ..." is new; another user or session is never retried; staged requests are planned again; switch off = as before).

## 12. As Built (phases C, D and the plan check, 2026-12-20)

The code of C (`planning/checklist.py`, the mapping in `planning/requirements.py`, `covers` in the planner prompt) was merged
earlier without its wiring; this section records what makes it work and the two checks that were still missing.

### 12.1 Switches (all in `orchestration`, all off by default, all reloadable from Settings)

| Switch | What it turns on | Extra model calls |
|---|---|---|
| `requirement_checklist` | phase C: the checklist beside the first planner call, mapping, one correction, carried to stage 2 and the outcome check | one small call (`chat` route, 4 s timeout) for a multi-part goal |
| `plan_check_llm` | the plan check (12.3) | one small call (6 s timeout) per multi-part plan, one more on the corrected plan |
| `outcome_check_judge` | phase D (12.4) | one small call (8 s timeout) when a part is `unchecked` |

`TaskOrchestrator.apply_goal_check_flags` sets them at start and from `config.reload._reload_planning` (group `planning`). They
are off because each adds a call whose value is measured first (G4: none for a single-part goal, at most one small call per check).

### 12.2 Checklist wiring (phase C)

- The planner flag `requirement_checklist` is set from the config (it was never set before). `Planner._record_requirements` keeps the
  checklist and the steps covering each part on `plan.metadata["requirements"]`.
- `OutcomeFlow.check` reads it (`requirements_from_record`) and passes it to `check_outcome`, so verdicts are per part
  (`r2 summarize it: NOT DONE`), not per step. A later stage gets the record as `context["requirements"]`
  (`_carried_requirements`); its plan merges its own steps into the same parts.
- `outcome_check._combine`: a part answered by the reply (`answered_in_reply`) or whose steps left no result (replaced by a re-plan) is
  `unchecked`, not `not_planned`; only a part with no step at all is `not_done: not_planned`.

### 12.3 Plan check by a model

- `planning/plan_critic.py`, prompt `planning.plan_check` v1.0.0. Runs in `Planner.create_plan` step 5, after the verifier and the
  coverage checks passed, for a multi-part goal whose plan has a tool step and does not end in `plan.continue` (not for an outline step,
  a recovery or a later stage). Input: the goal, the checklist, the plan as text (fenced `PLAN`, escaped, cut at 6000 characters,
  parameters cut at 240).
- Output is closed: `{"verdict": "ok" | "problems", "problems": [{"code", "step", "requirement"}]}` with `code` one of `missing_step`,
  `wrong_target`, `wrong_order`, `extra_step`, `wrong_value`; at most 3; a step or requirement id not in the plan is dropped. Code writes
  the correction (`plan_check: wrong_target (step task_2): ...`, fixed sentences); nothing the model wrote reaches the planner.
- A problem joins the soft gaps: ONE re-plan (shared with the coverage and checklist corrections), the corrected plan is checked once
  more and kept only if it has fewer problems. If it still has problems the plan runs (never blocking) and the problems stay on
  `plan.metadata["plan_check"]`. A timeout, an error or an unusable answer is a recorded skip and nothing else.
- Trace (planner span): `plan_check` (`ok` | `problems:N` | `skipped:<reason>`), `plan_check_ms`, `plan_check_retry`.

### 12.4 Outcome judge (phase D)

- `orchestration/outcome_judge.py`, prompt `orchestration.outcome_judge` v1.0.0. Only `unchecked` parts that have steps are sent (at most 8);
  the evidence is each step's output cut at 1200 characters (6000 in all), fenced `STEP_RESULTS` with its markers escaped.
- Answer per part: `done` | `not_done` (+ reason `missing_content`, `wrong_target`, `error_in_output`, `partial`, `off_topic`) | `unsure`. It
  turns `unchecked` into `done` or `not_done: judged` (`by: judge`) and changes nothing else: a code verdict is never overridden, `unsure`,
  a missing part, a timeout, an error or an unparsable answer keep `unchecked`. The reply gets the fixed phrase of the reason code.
- Without a checklist the parts are the plan's own steps, so a step with no declared contract (the search and summary of ISS-0391's
  request) is judged too. Trace (`orchestrator.outcome_check`): `by` (`code` | `code+judge`), `judge`, `judge_asked`, `judge_ms`, `judge_verdicts`.

### 12.5 Safety

Both new calls read untrusted text (a goal, a plan, tool output), so each follows the checklist's rules: input fenced and escaped, strict
closed-schema parsing, id validation against the plan, fixed wording for everything that reaches the planner or the reply, hard timeout,
every failure a skip. Neither can run, approve, re-run or block anything. Tests: `tests/planning/test_goal_check_models.py`,
`tests/orchestration/test_outcome_judge.py` (including a result or plan that tries to close its fence).

### 12.6 Known limits

- Off by default and not yet measured on the local model: the next step is a live comparison (`goal_met` known / unknown rate, false
  `not_done` rate of the judge, extra latency) before switching any of them on.
- The checks use the `chat` route (no own route yet); a slow chat model makes the timeouts skip them.
- The plan check judges the plan text only; it does not know which devices are online (the verifier and `device_issues` do).

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 0.1 | 2026-12-15 | Draft: requirement checklist, outcome check, retry without replanning |
| 0.2 | 2026-12-15 | Approved with the section 9 defaults; phases A (outcome check, `chat.reply` v1.8.0, `goal_met`) and B ("try again" reruns the same plan, behind `orchestration.retry_without_replan`) built; section 10 records them as built (ISS-0354) |
| 0.3 | 2026-12-20 | Bugfix ISS-0391: `_judge_read` no longer counts a diagnostic list (`missing_fields`) as the content list, so `text.render_list` with text is not `done_empty` and the reply no longer says "nothing found". Test: `test_an_empty_diagnostic_list_does_not_make_a_filled_text_result_empty` |
| 0.4 | 2026-12-20 | Phases C and D wired (`requirement_checklist`, `outcome_check_judge`), plan check by a model added (`plan_check_llm`), section 12; fixes the checklist's outcome verdicts (ISS-0392) |
| 0.5 | 2027-01-02 | Bugfix ISS-0535: a note that was written without tags was reported as "nothing found", in the reply and in the activity feed. What a tool does comes from the table of effects too, and empty labels of a text do not make it empty |
| 0.6 | 2027-01-02 | Bugfix ISS-0561: when a later stage cannot be planned, the block starts by saying the request is not finished and names the steps that ran. Test: `test_a_stage_that_could_not_be_planned_is_told_to_the_reply` |
| 0.9 | 2027-01-02 | Bugfix ISS-0569: the "request is not finished" finding (ISS-0561) no longer needs `orchestration.outcome_check`: with the check off, `unfinished_report` gives the reply that one line. Test: `test_an_unfinished_request_is_said_without_the_goal_check` |
