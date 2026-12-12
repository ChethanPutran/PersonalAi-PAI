# Task Verification (execution success is not task success)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-ORCH-021 |
| Title | Manifest postconditions, side-effect declarations and the checks run after an executor succeeds |
| Module | [01 Orchestration](../README.md) |
| Status | Approved |
| Implementation status | Implemented: `postconditions` and `sideEffects` in the manifest (models + JSON schema), deterministic checks, `verification_failed`, the irreversible-retry gate. No shipped plugin declares any yet (released plugin versions are immutable; new versions can) |
| Created / Updated | 2026-12-12 / 2026-12-12 |
| Version | 1.0 |
| Related | [failure_classification.md](failure_classification.md) (PAI-ORCH-019), [task_lifecycle.md](task_lifecycle.md) (PAI-ORCH-007), [../../02_plugin_system/manifest_and_schema.md](../../02_plugin_system/manifest_and_schema.md) |
| Implementation references | `tasks/verification.py` (`verify_output`), `plugins/manifest_models.py` (`Postcondition`, `CapabilitySpec.postconditions/sideEffects`), `plugins/manifest.schema.json`, `tasks/models.py` (`Task.postconditions/side_effects`), `tasks/manager.py` (`contract_for`, the check after `_run_pausable`, the gate in `_handle_failure`), `tasks/failure.py` |

## 2. Problem Statement

A device that returns `success` only says the call went through. An exit code of zero, an HTTP 200 or a plugin's `ok: true` does not mean the desired result exists: a folder listing can come back empty, a "generated" document can lack its sections. The backend had no way to check a result against what the capability promised, so a hollow success flowed into the next step and the reply. Separately, a timeout does not mean an action did not happen, yet every timeout was retried, including for actions that send, delete or buy.

## 3. Goals and Non-Goals

Goals: let a capability declare, in its manifest, deterministic checks on its result; fail the task when they do not hold; let it declare what running it again does, so an irreversible action is never re-sent after an unknown outcome. Prefer deterministic checks (no model, no I/O, no regular expressions from a third-party manifest).

Non-goals: semantic or LLM verification (opt-in, later), file-level checks on the device (the backend cannot see device files; a device plugin can verify its own file before it answers), goal-level verification, compensation.

## 4. Design

Manifest (`CapabilitySpec`): `postconditions` (at most 20) and `sideEffects`. Each postcondition is `{type, path?, n? | values? | text?, message?}`; `path` is a JSON pointer into the result (`""` = whole result). Types: `not_empty`, `has_field`, `min_items`, `one_of`, `contains` (table in `tasks/verification.py`). Pydantic and the JSON schema change together (`tests/plugins/test_manifest_schema.py`, `test_manifest_postconditions.py`).

The contract is copied from the manifest onto the runtime `Task` when it is created (`TaskManager.contract_for`), like `controls`: it never comes from the plan or the LLM.

Run time (`TaskManager._execute`): after the executor returns success, `verify_output(task.postconditions, result.output)`. A failure replaces the result with `success=False, retryable=False, error="Verification failed: <the failed checks>"` (the manifest's `message` is used when given). That error is classified `verification_failed` (the prefix is matched first and anchored, so no manifest text can change the class): not retried, recovery action `replan`. The output stays in the attempt record for diagnosis.

Gate (`_handle_failure`): when a failure `may_have_run` (timeout, lost device) and the capability declares `sideEffects: irreversible`, the task is NOT retried automatically; the error says why, the recovery action becomes `ask_user`, and a manual retry stays possible. Every other declaration, and no declaration, keeps today's retry behaviour.

## 8. Implementation Status

Implemented 2026-12-12.

## 9. Testing and Validation

`.venv/bin/python -m pytest tests/tasks/test_verification.py tests/plugins/test_manifest_postconditions.py tests/tasks/test_failure_classification.py tests/integration/test_retry_idempotency_recovery.py -q`: 26 check cases, manifest acceptance and refusal in both layers, a failed check not retried with its class and message stored, a passing check completing, an irreversible action sent once after a timeout, and the other declarations still retried.

## 10. Known Limitations and Future Work

1. No shipped manifest declares postconditions or `sideEffects` yet; existing plugin versions are immutable, so each plugin adds them in its next version.
2. The checks see the result the device returned. A claim about a file on the device (exists, opens, has sections) must be verified by the device plugin before it answers.
3. `reversible` is accepted and recorded but does not change behaviour yet (it is the hook for compensation).
4. `ask_user` and `replan` are recorded as the recovery action; acting on them is the replanning work.

## 11. Change History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-12-12 | Added |

## 12. References

[failure_classification.md](failure_classification.md), [../../ISSUES.md](../../ISSUES.md) (ISS-0237).
