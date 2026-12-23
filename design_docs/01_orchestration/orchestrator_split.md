# Splitting TaskOrchestrator

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-037 |
| Title | Move whole responsibilities out of `TaskOrchestrator`, one small change at a time |
| Module | [01 Orchestration](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2026-12-23 |
| Last Updated | 2026-12-23 |
| Version | 1.6 |
| Related Documents | [request pipeline](request_pipeline.md), [durable state](execution_engine/durable_state.md), [goal checks](dag_planner/goal_checks.md) |
| Related ADRs | none |
| Implementation References | `src/pai/orchestration/orchestrator.py`, `resume_flow.py`, `auto_resume.py`, `capability_effects.py`, `request_strategy.py`, `hierarchical_flow.py` |

## 2. Problem Statement

`orchestrator.py` had 3,474 lines and one class with 68 methods that plans, runs, retries, resumes, replies, checks outcomes and
keeps records. Unrelated changes meet in one file, and a test of one part has to build a stand-in for all of it.

## 3. Goals and Non-Goals

### Goals
- Each responsibility lives in one module that says in a `Protocol` what it needs from the orchestrator.
- The orchestrator keeps the request's path (`run`, `_run`, `_execute_plan`) and its public methods.
- Behaviour, traces, events and the public API stay the same in every step.

### Non-Goals
- A new framework, a dependency container, or an interface for every class. A piece moves only when it is a whole responsibility.
- Rewriting the logic while it moves.

## 4. Current Implementation

`HierarchicalFlow(host)` already works this way: a small stateless object made around the orchestrator when it is needed.

## 5. Proposed Design

The same pattern for the rest. A moved piece takes `host` and calls the host's own `_execute_plan`, so authorization, confirmation and
audit stay the ones every plan passes. Pure decisions become plain functions, with no host.

| Step | Moves out | To | Status |
|---|---|---|---|
| 1 | Resume, auto-resume, "is it safe to repeat", the request's pinned strategy | `resume_flow.py`, `auto_resume.py`, `capability_effects.py`, `request_strategy.py` | Done 2026-12-23 |
| 2 | "Try again" (`_retry_turn` and what it calls) | `retry_flow.py` | Done 2026-12-23 |
| 3 | Composing the reply (`_chat_reply`, `_ask_user`, `_say_directly`, `_deliver_text`) | `reply_composer.py` | Done 2026-12-23 |
| 4 | Outcome check, replanning a failed part, and what a failure means to the user and the trace | `outcome_flow.py`, `recovery_flow.py`, `failure_report.py` | Done 2026-12-23 |
| 5 | Plan records, memory storage, the memory sweep and remembering a failed run | `plan_records.py`, `run_memory.py`, `pending_question.py` | Done 2026-12-23 |
| 6 | `_run` itself, cut into named phases | stays in `orchestrator.py` | Done 2026-12-23 |
| 7 | `_execute_plan_body`, cut into its phases (tools, replanning, outcome check, reply, result) | stays in `orchestrator.py` | Done 2026-12-23 |

## 6. Design Alternatives

- One big rewrite: no point in between can be checked against today's behaviour.
- Mixins: the file gets shorter, but every method still sees all the state.

## 7. Implementation Plan

One pull request per step in the table. A step only moves code; a defect found on the way gets its own change.

## 8. Implementation Status

Step 1 done: `orchestrator.py` went from 3,474 to 3114 lines. `prepare_resume`, `run_resume`, `resume_plan` and `spawn_resume` stay as the
public entry points and call `ResumeFlow`.

Step 2 done: `RetryFlow.turn` decides what "try again" becomes; `orchestrator.py` has 2965 lines.

Step 3 done: `ReplyComposer` has `compose` (the model writes the reply), `say` (the planner's own answer) and `ask` (one question back);
`orchestrator.py` has 2520 lines. `_chat_reply`, `_say_directly` and `_ask_user` stay as one-line methods, because `HierarchicalFlow` and
the tests reach the reply through them.

Step 4 done: `OutcomeFlow.check` and `RecoveryFlow.replan`; the user messages, undo hints and trace summary of a failed run are plain
functions in `failure_report.py`. `orchestrator.py` has 2202 lines. `apply_goal_check_flags` stays, because the settings reload calls it.

Step 5 done: plain functions that take the store they write to; a failed run is remembered by `PendingQuestions` itself. `orchestrator.py`
has 2009 lines.

Step 6 done: `_run` went from 453 lines to 126 and reads as the list of phases: context, device snapshot, goal event, planning inputs, "try
again", route, plan, stages, what is kept. They share a `RequestTurn`. The order, the spans and the events are the same. The file has 2093
lines; the new method headers cost a little.

Step 7 done: `_execute_plan_body` went from 266 lines to 40; its phases share a `StageRun`. The file has 2123 lines (3,474 before step 1).
The split is finished. What is left in the class is starting and stopping its parts, running a request, and `execute_action`.

## 9. Testing and Validation

The existing suites are the proof: a moved piece keeps its tests, and only the name they reach it by may change. Step 1:
`.venv/bin/python -m pytest tests/plans tests/integration tests/orchestration tests/planning/test_planning_strategies.py -q`.

## 10. Known Limitations and Future Work

- `auto_resume.py` still imports the chat route's message formatter (it did before the move). It gets its own change.
- A host's private methods are part of these protocols. They get public names when a second kind of host needs them.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-23 | First version; step 1 |
| 1.1 | 2026-12-23 | Step 2 |
| 1.2 | 2026-12-23 | Step 3 |
| 1.3 | 2026-12-23 | Step 4 |
| 1.4 | 2026-12-23 | Step 5 |
| 1.5 | 2026-12-23 | Step 6; step 7 added |
| 1.6 | 2026-12-23 | Step 7; finished |
