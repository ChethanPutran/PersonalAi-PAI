# Taint and Untrusted Data (security view)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-009 |
| Title | Untrusted data: taint and approvals (security view) |
| Module | [08 Security](README.md) |
| Status | Approved |
| Implementation status | Implemented (with `orchestration.task_references`, on by default since 2027-01-02; scripts have taint of their own, PAI-ORCH-044, 6.3) |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2027-01-02 |
| Version | 1.1 |
| Related Documents | [../01_orchestration/dag_planner/task_output_transfer.md](../01_orchestration/dag_planner/task_output_transfer.md) (the design lives there; not repeated here), [consent_and_approval_binding.md](consent_and_approval_binding.md), [prompt_and_plugin_guards.md](prompt_and_plugin_guards.md) |
| Related ADRs | [ADR-0004](../99_architecture_decisions/ADR-0004-fan-out-security-settings.md) (fan-out limits, Proposed) |
| Implementation References | `src/pai/planning/taint.py`, `tasks/manager.py:445-502, 977-1013`, `security/manager.py:531-547`, `consent/models.py:116-118` |

## 2. Problem Statement

When a value read from a web page, file or model text is passed into a later action's parameters, the page's author can influence what the user approves.
The approval must not be silently skipped for such an action.

## 3. Goals and Non-Goals

### Goals
- A tainted action cannot use a remembered grant or pre-approval; it asks again, once only.

### Non-Goals
- How taint is computed and which capabilities are trusted: see the module 01 document.
- Blocking `$ref` into risky capabilities (planner, verifier and scheduler do that; module 01).

## 4. Current Implementation (security-relevant parts)

- Marking: the DAG scheduler sets `metadata.tainted_inputs` (`TAINTED_INPUTS_KEY`, `planning/taint.py:19`); the planner cannot.
- `TaskManager.apply_authorization` (`tasks/manager.py:445-502`): when tainted, a `pre_approved` context is not remembered (`_pre_approved_ids`, 463-465), and if a grant or pre-approval would have
  skipped the prompt (`_approval_was_skipped`, 436-443) the decision is changed to APPROVAL_REQUIRED with a reason naming the parameters (475-483).
  An action that never asks is not made to ask (test below).
- `_confirm_gate` (994-1013): a tainted task skips the standing-grant lookup.
- `SecurityManager.confirmation_info` (`manager.py:540-543`): for a tainted task `allowed_scopes=[once]`, `can_bind_params=False`, `untrusted_inputs` filled; the client dialog warns.
- Server-side attachments, file text and tool output reach the model only through boundary-wrapped, guarded blocks (PAI-SEC-006); they never reach the planner for chat attachments (CLAUDE.md).

### Limitations and known issues
- `TaskAuthorization.pre_approved` is set on the task object from the context (`tasks/manager.py:460`) even when tainted. It is `exclude=True`, so a database-backed task store (the production one,
  `TaskRepository`, `app_context.py:219`) drops it on reload; with the in-memory `TaskStore` the same object would keep it and `_confirm_gate` step 1 (996) would honour it. Only the in-memory
  store (tests) is affected; needs verification before anyone relies on the in-memory store.
- Since 2027-01-02 values flow between tasks by default, in scripts and in JSON plans (`orchestration.task_references`), so `task_reference_taint` (also on by default) matters in every installation. Switching it off removes the fresh question for untrusted values.

## 5. Proposed Design

None here; fan-out security limits are proposed in ADR-0004.

## 6. Design Alternatives

See module 01.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Taint forces once-only approval | Done | `tasks/manager.py`, `security/manager.py` |
| 2 | Clear `pre_approved` explicitly when tainted | Not started | `tasks/manager.py:460` |

## 8. Implementation Status

Implemented. Verified by `tests/planning/test_task_taint.py` (run 2026-12-11 with two other files: 33 passed): pre-approval does not cover a tainted value, an action that never asks is not made to ask, the gate skips standing
grants for a tainted task, the dialog offers once only.

## 9. Testing and Validation

Add a test with the in-memory `TaskStore` that a tainted, pre-approved task still pauses.

## 10. Known Limitations and Future Work

See section 4.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2027-01-02 | 1.1 | Values flow between tasks by default | Decision of the owner (PAI-ORCH-046, 4.6) |

## 12. References

`CLAUDE.md` "Task references", "Taint".

## Deep audit 2026-12-11

**ISS-0016 settled: PARTIAL.** Reproduced: a tainted task with `pre_approved=True` on the in-memory `TaskStore` RUNS WITHOUT A PROMPT, because `apply_authorization`
stores `pre_approved` on the task object (`tasks/manager.py:460`), the in-memory store hands the same object back, and `_confirm_gate` step 1 (`manager.py:996`) returns before the
taint check at 1002. With the production `TaskRepository` (`app_context.py:219`; `TaskAuthorization.pre_approved` has `exclude=True`, `tasks/models.py:301`) the same task
PAUSES for `act.low`, `act.med` and `shell.exec` (run: `adv/test_adv2.py`). The taint + remembered grant case pauses with scopes `[once]` on both stores. So the defect is latent (tests and any future in-memory deployment), not a production bypass. Fix: clear `pre_approved` when tainted in `apply_authorization`. See [authorization_matrix_results.md](authorization_matrix_results.md).
