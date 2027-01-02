# Failure Classification and Recovery Actions

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-019 |
| Title | Failure classification: class, recovery action, retry decision |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented: classification, retry decision, backoff factor and jitter. `retry` and `reselect_device` are acted on (a task whose device was lost moves to another capable device, see below); `repair_input`, `replan` and `ask_user` are acted on by replanning (PAI-ORCH-022) and the irreversible-retry gate (PAI-ORCH-021) |
| Created / Updated | 2026-12-12 / 2027-01-01 |
| Version | 1.4 |
| Related | [task_lifecycle.md](task_lifecycle.md) (PAI-ORCH-007), [execution_records_and_provenance.md](execution_records_and_provenance.md), [../../06_executors/device_executor_protocol.md](../../06_executors/device_executor_protocol.md) |
| Implementation references | `src/pai/tasks/failure.py` (`FailureClass`, `RecoveryAction`, `FailureAnalysis`, `classify_failure`), `tasks/manager.py` (`_handle_failure`), `tasks/models.py` (`TaskRetryPolicy.delay_for`, `Task.failure_class`) |

## 2. Problem Statement

Retry was one boolean (`retryable`) plus a fixed exponential backoff. Every failure the executor did not mark was retried the same way: a missing parameter was retried three times with backoff, a rate limit was retried after a couple of seconds, a permission denial relied on one `isinstance` check, and nothing recorded WHY a task failed beyond a message string. Later recovery (re-select a device, repair an input, replan a subgraph, ask the user) needs a stable name for the kind of failure.

## 3. Goals and Non-Goals

Goals: one deterministic classifier (no model); a closed set of failure classes; a recovery action per class; the retry loop and the trace use it; an unknown error is reported at once (ISS-0492; it was retried with backoff until 1.2).

Non-goals (separate roadmap items): acting on `reselect_device`, `repair_input` and `replan`; compensation and rollback; post-execution verification (it will produce `verification_failed`).

## 4. Design

`classify_failure(error, exc=, timed_out=, executor_retryable=)` returns a frozen `FailureAnalysis(failure_class, action, retryable, reason, may_have_run, backoff_factor)`.

Precedence: (1) an executor that said `retryable=False` is never retried; (2) `timed_out`; (3) the exception type; (4) message patterns, specific before general; (5) `UNKNOWN`.

| Class | Action | Same call retried? | `may_have_run` | Backoff |
|---|---|---|---|---|
| transient, network, executor_unavailable | retry | yes | no | x1 |
| rate_limit | retry | yes | no | x4 |
| external_service (502/503/504) | retry | yes | no | x2 |
| timeout | retry | yes | **yes** (outcome unknown) | x1 |
| device_lost | reselect_device | yes | **yes** | x1 |
| invalid_input | repair_input | no | no | |
| missing_dependency | replan | no | no | |
| permission | ask_user | no | no | |
| device_setting | ask_user | no | no | switched off on the device; "try again" reruns it |
| resource_exhausted | reselect_device | no | no | |
| verification_failed, plan_error | replan | no | no | |
| unknown | abandon | no (yes when the plugin's answer says `retryable: true`) | no | |

A permission failure is a decision, not a glitch: it is never retried and no recovery may replace it with a broader action.

`TaskManager._handle_failure` computes the analysis, retries only if the executor, the classification, the manifest (`task.retryable`) and the budget all allow it, stores `Task.failure_class`, and records `failure_class`, `recovery_action` and `may_have_run` on the `task.handle_failure` span. `TaskRetryPolicy.delay_for(attempt, factor)` multiplies the wait by the class's factor and spreads it by `jitter` (default +/-20%) so many tasks failing together do not retry in the same instant.

## 5. Behaviour changes

- Exceptions that are inputs errors (`ValueError`, `TypeError`, `KeyError`), a missing file or module, and `PermissionError` are no longer retried by the generic error path (they used to be, except `PermissionError`).
- Device and executor failures whose text names an invalid parameter, a missing dependency or a denial are no longer retried; a plugin that marks its own failure retryable is still subject to the text rules (see limitation 2).

## 4b. One approval, one run

A one-time approval answers for one call. Sending the call again would show the same dialog again, and letting the old approval answer would run an action twice on one "yes", when the first attempt may have done part of its work. So `_handle_failure` does not retry a step whose approval is used up (`tasks/approval_use.py`, `approval_is_used_up`): it fails with "(not retried automatically: it would need your approval again)" and action `ask_user`. A session or permanent grant and a server pre-approval still cover a retry. A step with untrusted inputs, or one the admin policy asks about each time, is never retried automatically. "Try again" asks as before.

## 4a. Device re-selection (`reselect_device`)

When a retry follows a `device_lost` failure, `TaskManager._reselect_device` runs after the backoff and before the call is sent again: it asks the capability resolver and device selector for another device that offers the capability (never one already tried: `Task.metadata["tried_devices"]`), points the task at it and re-authorizes it with `authorize_task`, which replays the trusted facts kept on the task (origin, agent, source device, scope) and applies the NEW device's remote-access switches and permissions. The move happens only on a plain ALLOW. It never happens when the plan NAMED a device (`device_pinned`), when the task carries untrusted values, or when the new device would need an approval, a denial included: the task then keeps retrying where it was, as before. `task.device_changed` is published with `from_device_id` / `to_device_id`. A failure that `may_have_run` on an `irreversible` capability is not retried at all, so it is never moved either.

## 8. Implementation Status

Implemented (2026-12-12): module, retry integration, `Task.failure_class`, jitter and backoff factor.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/tasks/test_failure_classification.py tests/integration/test_retry_idempotency_recovery.py -q`: 22 table cases, precedence, `may_have_run`, backoff/jitter, a rate limit waiting 4x and an input error attempted once with its class stored.

## 10. Known Limitations and Future Work

1. `may_have_run` is recorded but nothing yet refuses a retry of a non-idempotent action after a timeout; that needs per-capability `side_effects` declarations (roadmap phase 3).
2. Message patterns are heuristics. An executor cannot yet say "retry this despite the text"; `TaskResult.retryable` defaults to true, so only an explicit `False` is distinguishable; a plugin answer with `retryable: true` is honoured for an unknown error only.
3. `repair_input` and `replan` act through the replanning flag (off by default); `ask_user` through the irreversible-retry gate and the confirmation gate.
4. A step approved once is not retried after a short network problem either: the user has to ask again.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-12 | Added |
| 1.1 | 2026-12-12 | `reselect_device` is acted on: a lost device's task moves to another capable device when it can be authorized without asking again |
| 1.2 | 2026-12-30 | An unknown error is not retried; a step whose one-time approval is used up is not retried (4b); a bare "busy" is `executor_unavailable` (ISS-0492) |
| 1.3 | 2026-12-31 | Every error code of the registry plugins has a class or a written reason to have none ([intelligent_executor.md](intelligent_executor.md) 4.3, ISS-0518) |
| 1.4 | 2027-01-01 | What may not be sent twice after an unknown outcome comes from a table in code (`security/risk/effects.py`), not only from `sideEffects`, which no plugin declares (ISS-0520) |
| 1.5 | 2027-01-02 | `device_setting`: something switched off on the device (`location_off`). Still never worked around (`NEEDS_THE_USER`), but no longer read as a refusal: "try again" runs it again (ISS-0566) |

## 12. References

[task_lifecycle.md](task_lifecycle.md), [../../ISSUES.md](../../ISSUES.md) (ISS-0233).
