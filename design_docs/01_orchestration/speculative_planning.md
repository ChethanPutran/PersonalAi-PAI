# Speculative planning (plan while the fast router classifies)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-036 |
| Title | Plan at the same time as the fast router's classifier call, not after it |
| Module | [01 Orchestration](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2026-12-20 |
| Last Updated | 2026-12-20 |
| Version | 1.0 |
| Related Documents | [PAI-LLM-012](../10_llm_and_voice/fast_planning_defaults.md), [request pipeline](request_pipeline.md), [planning strategies](dag_planner/planning_strategies.md) |
| Related ADRs | none |
| Implementation References | `src/pai/orchestration/fast_route.py` (`FastRouter.quick` / `classify`), `src/pai/orchestration/orchestrator.py` (`_plan_while_classifying`), `src/pai/planning/held_events.py` (`HeldEvents`), `src/pai/planning/planner.py` (`_publish`, `release_held_events`), `src/pai/config/models/orchestration.py` (`speculative_planning`) |

## 2. Problem Statement

The fast router decides CHAT (skip the planner) or ACT. Its rules decide most turns at no cost; the rest wait for a
small classifier model call BEFORE planning starts. In 334 stored requests that call ran on 19 of 71 routed turns, took
2.1 to 2.5 s, and every one of them answered ACT, so the user waited for the classifier and then for the plan.

## 3. Goals and Non-Goals

### Goals
- A turn the rules cannot decide costs max(classifier, planner) instead of their sum.
- A turn the classifier calls CHAT behaves exactly as before (chat-only plan), and nothing of the discarded plan is
  shown to the user.

### Non-Goals
- Changing the rules or the classifier. Speculation for the hierarchical strategy or for "try again" turns.

## 4. Current Implementation

`TaskOrchestrator` awaited `FastRouter.decide(goal)` in the `orchestrator.route` span, then planned in
`orchestrator.planner`.

## 5. Proposed Design

### Components
- `FastRouter.quick(goal)`: the no-model part (disabled / rule), or None. `FastRouter.classify(goal)`: the model call
  (never raises; failure = ACT). `decide` = `quick or classify`, unchanged for other callers.
- `TaskOrchestrator._plan_while_classifying(strategy, goal, context)`: starts the strategy's first plan as a task and
  awaits the classifier (span `orchestrator.route_classifier`: `route`, `how`, `plan_ready_first`). ACT: release the held
  events, return the plan. CHAT: cancel the plan, drop its events, return `Planner.chat_only_plan`.
- `HeldEvents` (`planning/held_events.py`): set in a `ContextVar` inside the speculative task only. `Planner._publish`
  holds `plan.created`, `plan.rejected` and `chat.status` while undecided; `release` publishes them in order (events
  that arrive while it drains queue behind them), `drop` swallows them and anything the cancelled run still publishes.

### Execution Flow
1. Route span: `quick` decides, or (switch on, no retry turn, not hierarchical) `how = "llm_while_planning"`.
2. Planner span: `_plan_while_classifying`; the span gets `speculative_planning = act|chat`, and `fast_chat_path` on CHAT.
3. Superseded runs, failures and replans work as before: a plan failure on ACT raises as before; on CHAT it is moot.

### Security and Reliability
Nothing runs before the decision: planning only reads (capabilities, memory, history) and calls the planner model;
tasks start after the planner span. A discarded plan costs one planner call, attributed to the user like any other.

## 6. Design Alternatives

- Shorter classifier timeout: saves less (the call itself is the cost) and turns more doubtful turns into ACT anyway.
- Drop the classifier: every unclear chat turn would pay a planner call plus a reply call.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Split `FastRouter.decide` | Done | `fast_route.py` |
| 2 | Hold planner events | Done | `held_events.py`, `planner.py` |
| 3 | Orchestrator path + switch `orchestration.speculative_planning` (default on) | Done | `orchestrator.py` |

## 8. Implementation Status

Implemented 2026-12-20 (branch `perf/fast-planning`). Switch: `orchestration.speculative_planning` (restart to change).

## 9. Testing and Validation

`tests/orchestration/test_speculative_planning.py`: total time is max not sum; ACT publishes held events in order (plan
ready first, or classifier first); CHAT (plan finished or still running) publishes nothing and returns the chat-only
plan; a failed unneeded plan is not an error; a failed needed plan fails as before; `quick` makes no model call;
release keeps order when events arrive while draining. `tests/orchestration/test_fast_route.py` unchanged and passing.

## 10. Known Limitations and Future Work

- On a CHAT answer the planner call is paid for nothing (rare: those turns ended ACT in every stored trace).
- Not used for hierarchical planning or "try again" turns (they keep classify-then-plan).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-20 | 1.0 | Initial design and implementation | The classifier delayed a quarter of acting requests by 2.1 to 2.5 s |
| 2026-12-20 | 1.1 | With main's requirement checklist (PAI-ORCH-035 phase C), a plan's checklist model call is a separate task: a plan cancelled before awaiting it (CHAT, superseded) left it running and billing. `Planner._start_checklist` now cancels it when the task that started it ends (a finished plan has already awaited it). Test: `test_a_cancelled_plan_does_not_leave_its_checklist_call_running` (fails without the change) | Merge with main |
| 2027-01-02 | 1.2 | A bare "yes" to a reply that ends by offering something is ACT by rule (`fast_route.accepts_offer`), never small talk (ISS-0565). Test: `test_reply_review_fixes.py` |

## 12. References

- `src/pai/orchestration/fast_route.py` module docstring (why the fast path exists).
