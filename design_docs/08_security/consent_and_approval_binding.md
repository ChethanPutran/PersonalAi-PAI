# Consent and Approval Binding

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-003 |
| Title | Consent scopes, grants and parameter binding |
| Module | [08 Security](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [authorization_pipeline.md](authorization_pipeline.md), [risk_registry_and_policies.md](risk_registry_and_policies.md), [taint_and_untrusted_data.md](taint_and_untrusted_data.md), [../01_orchestration/task_scheduler/scheduled_actions.md](../01_orchestration/task_scheduler/scheduled_actions.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/consent/` (`binding.py`, `limits.py`, `manager.py`, `models.py`, `repository.py`), `security/manager.py` (`confirmation_info_for` 495, `grant_from_confirmation` 605, `grant_agent_tools` 549), `policies/builtin/approval_policy.py`, `tasks/manager.py` (`_confirm_gate` 977) |

## 2. Problem Statement

Asking on every call is unusable; remembering approvals broadly is dangerous (approving `ls` must not approve `rm`). Approvals need a
server-enforced ceiling by risk, and for a few capabilities a mandatory tie to the exact parameters.

## 3. Goals and Non-Goals

### Goals
- Three scopes: once (never stored), session (one session id, 8 h), always (revocable, default 90 days, max 365).
- The client's request never widens what the server allows.
- Bound capabilities cannot be approved "for any parameters", at creation or at match time.

### Non-Goals
- Approving by voice: voice origin needs on-screen approval (PAI-SEC-004, `OriginPolicy`).
- Per-schedule standing consent: that is the scheduler's (`scheduled_actions.md`), sharing only `canonical_parameters`.

## 4. Current Implementation

### Scope ceiling (`consent/limits.py`)
`max_scope = min(risk default, manifest maxGrantScope, ONCE if always-approve)`; low/medium allow always, high allows session, critical once
(`_RISK_MAX`, 23-28). The manifest can only tighten (44-45 logic). `allowed_scopes` returns every scope up to the ceiling. Constants:
`SESSION_TTL` 8 h, `DEFAULT_ALWAYS_DAYS` 90, `MAX_ALWAYS_DAYS` 365, `MAX_ACTIVE_GRANTS_PER_USER` 200 (18-21).

Risk shown to the user is `max(manifest risk, static registry, pipeline's dry-run risk)` so a manifest cannot under-declare
(`security/manager.py:505-517`). Unknown risk strings are treated as HIGH (`limits.py:36`).

### Binding (`consent/binding.py`)
`ParamBinding` modes: `any` (hash ''), `exact` (sha256 of all parameters in canonical JSON), `keys` (hash of listed keys; at most 20; names must
match `^[A-Za-z_][A-Za-z0-9_.\-]{0,63}$`). `BOUND_PARAMETERS` (82-92):

| Capability | Must be pinned |
|---|---|
| `shell.exec` | `command` |
| `transfer.send` | `path`, `to_device` |
| `transfer.stage` | `path`, `from_device` |
| `process.kill` | `pid` |
| `docker.start/stop/restart` | `container` |

`binding_allowed` accepts `exact`, or `keys` that include every required key; `any` is refused (99-106). `default_binding_for` suggests
`keys` over the required ones; `computer.*` defaults to `any` because every call differs (113-122). The preview masks values whose name looks
secret (125-143).

### Grants (`consent/manager.py`)
- `create_grant` enforces, server-side: scope not once (`scope_not_storable`), scope within the allowed list (`scope_not_allowed`),
  `binding_too_broad` (106-109), `binding_invalid` for bound keys the call lacks, `session_required`, `days_invalid` (99-123). Re-approving
  the same thing replaces the old grant; a user is capped at 200 active grants with least-recently-used eviction (134-144).
- `find_grant` (53-75) is the single matcher used by both the pipeline and the confirm gate. It skips any stored grant that fails
  `binding_allowed` ("never trust a stored over-broad grant", 69), prefers parameter-bound over `any`, and returns `None` if the store fails
  (fail toward asking, 62-66).
- `ConsentGrant.covers` (82-94): active, same (user, plugin, capability, device), session grant matches its session id, binding matches.
- `SqlConsentGrantRepository` persists grants when a database exists (`security/manager.py:146`); the older permission-level
  `ConsentRecord` store is in memory (`manager.py:89`).

### Confirmation flow
`TaskManager._confirm_gate` (977): (1) server pre-approval, (2) a standing grant via the same `find_grant` (skipped when the task is tainted),
(3) otherwise pause and publish `task.confirmation_requested` with `ConfirmationInfo`. `POST /tasks/{id}/confirm` carries `GrantRequest`; the
server re-derives `ConfirmationInfo` and rejects a scope outside `allowed_scopes` (`grant_from_confirmation`, 610-615). A once approval is
audited, not stored (617-622). Tainted tasks are limited to once and cannot bind (`manager.py:540-543`).

### `input_grant_scope`
`config/models/security.py:74`: `once` (default) or `session`. `ApprovalPolicy.always_approve_for` (`approval_policy.py:26-37`) returns
`{camera.control, input.control}` for `once` and `{camera.control}` for `session`; `always_approve_from_config` feeds both the policy and
`limits.allowed_scopes`, so what the dialog offers and what the policy enforces cannot disagree.

### Agent tools
`grant_agent_tools` (549) lets one dialog grant a session approval to the other tools of an agent, skipping any tool whose binding would need
pinning, whose ceiling is below session, or that cannot be resolved (555-576).

### Limitations and known issues
- Grants are matched by exact capability id; two plugins exposing the same id on the same device are distinguished by `plugin_id` only.
- Grants live in the database; the audit trail of grant use is in memory (PAI-SEC-008).
- A grant is per (user, plugin, capability, device); revoking a device does not obviously revoke its grants (not audited, needs verification).

## 5. Proposed Design

None.

## 6. Design Alternatives

Rejected by the code's own comments: listing shell as hard-denied (replaced by HIGH + pinned command), and letting the dialog offer "any
parameters" for bound capabilities (hidden through `required_binding_keys`, enforced server-side).

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Scope ceiling by risk and manifest | Done | `consent/limits.py` |
| 2 | Binding with mandatory keys | Done | `consent/binding.py` |
| 3 | Durable grants | Done | `consent/repository.py` |
| 4 | Revoke grants when a device is removed | Needs verification | none found |

## 8. Implementation Status

Implemented, Verified. `tests/consent/test_shell_command_binding.py` (8: asks always, only once/session offered, pins command, any refused,
over-broad stored grant ignored), `test_input_grant_scope.py` (12, 2 skipped), `test_scopes.py` (21), `test_routes.py` (17),
`test_agent_tools_grant.py`, `test_builtin_confirmation.py`, `test_preflight_device_scope.py`; all within 153 passed, 2 skipped (2026-12-11).

## 9. Testing and Validation

Acceptance: `any` binding on `shell.exec` returns `binding_too_broad`; a session grant for `ls` does not cover `rm`; camera control offers
once only under both `input_grant_scope` values. All asserted by the tests above. The two skips are conditional on session grants existing.

## 10. Known Limitations and Future Work

Grant expiry on a clock-skewed SQLite value is handled (`_aware`, `models.py:39-42`). No UI-side claim was audited (Flutter is module 13).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

## 12. References

`CLAUDE.md` "Security Notes" (shell, input grant scope); `tests/consent/consent_kit.py`.

## Deep audit 2026-12-11

Adversarial cases run through the real classes ([authorization_matrix_results.md](authorization_matrix_results.md), section 5.5). Verified outcomes:

| Attempt | Result |
|---|---|
| Reuse an approval for params A on params B (`pwd` -> `pwd; id`, `pwd `, `PWD`) | asks again (hash over canonical JSON; exact for the pinned key) |
| Vary an unpinned parameter (`cwd` added) under a `keys=[command]` grant | runs (by design; `BOUND_PARAMETERS["shell.exec"] = ("command",)` pins only the command). For `transfer.send` the pinned keys are `path` and `to_device`, so `dest_path` can vary under a session grant |
| Widen binding: `any`, `keys=[timeoutSec]`, unknown key, empty keys | `binding_too_broad`, `binding_too_broad`, `binding_invalid`, validation error |
| `always` on HIGH, session on camera control | `scope_not_allowed` |
| Another session, another user | asks again |
| Replay `grant_from_confirmation` for the same task twice | the service accepts it (a re-approval replaces the first grant: one row); the route blocks it with 409 because the task is no longer PAUSED. Service-level calls (agents) are not guarded |

Not verified: grants and `find_grant` against PostgreSQL; `agent_tools` widening (see [authorization_pipeline.md](authorization_pipeline.md) deep audit).

## Change 2026-12-22 (low-severity batch)

ISS-0198: `SecurityManager.grant_consent`, `revoke_consent` and the `remember_consent_for` parameter were deleted (no callers).
