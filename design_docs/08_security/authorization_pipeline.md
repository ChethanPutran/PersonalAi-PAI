# Authorization Pipeline

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-001 |
| Title | Authorization pipeline (`SecurityManager.authorize`) |
| Module | [08 Security](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [consent_and_approval_binding.md](consent_and_approval_binding.md), [risk_registry_and_policies.md](risk_registry_and_policies.md), [permissions_and_scopes.md](permissions_and_scopes.md), [remote_access_rule.md](remote_access_rule.md), [audit_log.md](audit_log.md), [../01_orchestration/execution_engine/task_lifecycle.md](../01_orchestration/execution_engine/task_lifecycle.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/manager.py` (`authorize` 194, `authorize_task` 404, `verify_task_tokens` 436, `preflight` 656), `security/authorization/manager.py`, `request.py`, `context.py`, `decision.py`, `enforcement.py`, `src/pai/tasks/manager.py` (`apply_authorization` 445, `_confirm_gate` 977, `_execute` ~1119) |

## 2. Problem Statement

A capability call arrives from a model-made plan, an agent, a schedule or a voice request. Nothing in that call can be trusted to say
what it needs, how risky it is, or whether the user agreed. The server must derive those facts itself, fail closed, and leave proof
that the user's decision, not the model's, let it run.

## 3. Goals and Non-Goals

### Goals
- Required permissions, confirmation flag and risk come only from trusted sources (manifest, static registry, server config).
- Any error or unknown fact denies.
- An approval resolves "approval required" but never a deny.
- The executor only runs what carries a valid token bound to this task.

### Non-Goals
- Authorizing built-in capabilities: `TaskManager.run` skips device authorization when `target.requires_device` is false
  (`src/pai/tasks/manager.py:660-668`); built-ins that must ask opt in through `confirming_builtins`.
- Re-checking on the device (the device agent does its own checks; module 03).

## 4. Current Implementation

### Execution flow

`TaskManager.run` (`tasks/manager.py:641-662`) calls `SecurityManager.authorize(...)` for device-run plugin capabilities, then
`apply_authorization` (445) stores the outcome, `_confirm_gate` (977) asks the user when needed, and `_execute` re-authorizes with
`approved=task.requires_confirmation` (about line 1119) just before dispatch and calls `verify_task_tokens`.

Note (2026-12-11, CLAUDE.md corrected): `TaskSpec.requires_confirmation` is never read from model output; the decomposer leaves it `False`, so it is only a seed. Whether a call asks is decided at run time from the manifest, the user's grants and taint (`SecurityManager.authorize`, the `task.confirm` span). See ISS-0207.

`SecurityManager.authorize` (`manager.py:194-402`), in order, each step returning DENY on failure:

1. Plugin enabled for this user (`UserPluginRepository.is_enabled`, line 265).
2. Remote access: `remote_access_denial(kind="invoke")` (275-282), see [remote_access_rule.md](remote_access_rule.md).
3. Capability must be declared in the plugin manifest (286-289); `ManifestFacts` (`requires_confirmation`, reason, `approved`) is built from
   the manifest and the caller's `approved` flag (292-296), never from parameters.
4. Each manifest permission resource becomes one `AuthorizationRequest` (permission = the first registered action of that resource, 308-312).
5. Scope context is assembled from trusted inputs: caller scope, the user's per-device folder settings (`_device_path_policy`, 423),
   then the manifest's `allowedRoots` (101-110, 325-330). A read-only device setting denies the capabilities in `READ_ONLY_BLOCKED` (321-322).
6. `AuthorizationManager.authorize` (`authorization/manager.py:21-47`): validate permission, scope (DENY on failure), classify risk, consent
   (`check_with_grants`), policies, combine (deny overrides, then approval, then allow, default deny), then
   `approved` converts only APPROVAL_REQUIRED to ALLOW (`authorization/manager.py:59-61`), issue a token (not on `dry_run`), audit. Any exception is a DENY.
7. The first non-ALLOW decision is returned (357-358). With several permissions one token per permission is attached (`final.tokens`, 369-373).
8. A capability with no manifest permissions is gated only by `requireConfirmation`, using `find_grant` for a standing approval (375-402).

`dry_run=True` runs everything but audits nothing and mints no token; `preflight` (656), `confirmation_info_for` (495) and the scheduler
(`scheduler/validation.py:250`) use it.

### Task tokens

`TokenIssuer` (`tokens/issuer.py`) makes an HMAC-SHA256 token (process-random 32-byte key, 300 s lifetime) over subject, plugin,
permission, action, resource, task id, capability, device id and scope. `TokenValidator` rejects bad signature, expiry and any mismatch
of plugin, capability, device or task id. See [authentication_and_tokens.md](authentication_and_tokens.md).

### Limitations and known issues
- `AuthorizationRequest.parameters` is a read-only view, but the manifest-to-permission mapping is by resource only (PAI-SEC-005).
- `authorize` skips the remote-access check when `self.device_manager` is `None` (line 276). `_on_initialize` refuses to start without one
  (line 180), so only a bare-constructed manager (tests) is affected.
- `preflight` passes `approved=is_admin and admin_pre_approval_covers(...)`: an admin skips the confirmation prompt on the local tester path,
  except for a HIGH/CRITICAL or parameter-bound action (ISS-0438, `security/risk/pre_approval.py`); the admin flag is decided by the server.
- `TaskManager.apply_authorization` carries a large commented-out block (`tasks/manager.py:608-638`) from an earlier design.

## 5. Proposed Design

None. This documents what exists.

### Error handling
Deny reasons are plain strings surfaced to the user (`tasks/user_errors.py` maps some). A broken consent store never allows: it means "ask".
A policy that raises yields DENY (`policies/evaluator.py:13-14`).

### Security and reliability
Identity chain is user, agent, task, plugin (`on_behalf_of`); the user id is never lost (`request.py:117`, `principal_key` 175). Every
mapping in a request is frozen (`request.py:146-147`). Tokens are not persisted (`TaskAuthorization.tokens` is `exclude=True`,
`tasks/models.py:303`), neither is `pre_approved` (301): a recovered task is re-authorized and re-asked.

## 6. Design Alternatives

Not recorded in source. The comment-out in `tasks/manager.py` shows an earlier `build_request / evaluate / enforce` split on the authorizer
that was replaced by the single `authorize` facade.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Pipeline and facade | Done | `security/manager.py`, `authorization/` |
| 2 | Task-bound tokens verified before dispatch | Done | `manager.py:436`, `tasks/manager.py` (~1131) |
| 3 | Action-aware manifest permissions | Not started | PAI-SEC-005 |
| 4 | Remove dead code and stale README | Not started | `src/pai/security/README.md` |

## 8. Implementation Status

Implemented and Verified: `tests/security/test_security.py` (13 tests: consent, scope, critical denied, shell asks even with consent, camera
approval, fail-closed unregistered permission, immutable request, audit without secrets), `tests/security/test_authorization_tokens.py`
(manifest confirmation then task-bound token), `tests/consent/test_scopes.py`, `tests/scheduler/test_authorize_dry_run.py` (not run).
Run 2026-12-11: `tests/security tests/consent`: 153 passed, 2 skipped.

## 9. Testing and Validation

Covered: fail-closed paths, approval never beating a deny (`tests/consent/test_scopes.py`: `danger.exec` stays denied with `pre_approved`),
token binding. Not covered by a test found: the `device_manager is None` branch; the `preflight` admin path beyond `tests/consent/test_routes.py`.

## 10. Known Limitations and Future Work

- Add a test that pins "unknown manifest resource denies" at the pipeline level (only the registry-level test exists).
- Document the decision in an ADR if action-aware permissions are added.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

## 12. References

`CLAUDE.md` "Security Notes"; [request_pipeline.md](../01_orchestration/request_pipeline.md).

## Deep audit 2026-12-11

Traced end to end and exercised with the real `SecurityManager`, `ConsentManager` (SQL repository), `TaskManager` and a fake device ([authorization_matrix_results.md](authorization_matrix_results.md), section 5.5).
Implementation status stays Implemented; now Verified for: voice, agent, scheduled and plugin origins all wait for on-screen approval for `shell.exec`;
a once approval does not cover a repeat; a session grant covers exactly the approved command, session, device and user.

Corrections and additions found while tracing:
- `SecurityManager.authorize(..., remember_consent_for=...)` (`manager.py:359-365`) has NO caller in `src/`; it would write a permission-level, parameter-unbound legacy consent record. Dead today, a widening trap if wired (a record keyed by user, plugin and permission matches any parameters).
- `SecurityManager.grant_consent` (`manager.py:462`) has no caller either (the schedule route has its own `grant_consent`).
- `RiskPolicy` runs only inside the per-permission loop, so a manifest capability declaring `risk: critical` but no permission resources is ALLOWed when approved (it is then limited to once-only scope by `limits.max_scope`). The CRITICAL hard deny is real for capabilities with a permission resource (`system.execute`: "Critical-risk operation blocked", run).
- The permission a manifest resource resolves to is the first registered declaration of that resource (`manager.py:308-312`). Run: `filesystem` -> `filesystem.read` (low), `notifications` -> `notifications.send`; a manifest resource named `generic` resolves to no declaration (run: `None`), so such a capability is denied "No registered permission". See ISS-0011 in [risk_registry_and_policies.md](risk_registry_and_policies.md).
- `ScopeContext`/`ConfirmationInfo`: a `session` grant made through `grant_agent_tools` covers every other tool of the agent for ANY parameters at HIGH risk too (`manager.py:546-572`: allowed when `SESSION` is in the scopes, only bound-parameter capabilities are skipped). It is opt-in (`agent_tools: true` on the confirm call, the dialog lists the tools) but one click widens to every tool of the agent; the tool list can come from the model-chosen `auto` set of `POST /agents`.
