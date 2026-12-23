# 08 Security

| Field | Value |
|---|---|
| Document ID | PAI-SEC-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read; `tests/security tests/consent`: 153 passed, 2 skipped, 8 warnings) |
| Out of scope | `src/pai/memory/safety/` (memory module), the device-side checks in `device/src/pai_device/` (module 03) |

## Responsibilities

Decides whether a capability may run, for whom, on which device, and with what proof:

- Login (bcrypt, HS256 JWT) and the device-scoped credential.
- The authorization pipeline: plugin enabled, remote-access switch, manifest permissions, scope, risk, consent, policies, signed task token, audit.
- Consent: once / session / always approvals and their parameter binding.
- The static risk registry and the built-in policies.
- Guards for model text (`PromptGuard`, `StreamingSanitizer`) and the (unwired) `PluginGuard`.
- The per-device remote-access rule and the audit log.

It does **not** decide what runs (that is [orchestration](../01_orchestration/README.md)), run anything
([executors](../06_executors/README.md), the device agent), or guard memory writes.

## Packages

| Package | Role |
|---|---|
| `src/pai/security/manager.py` | `SecurityManager`: `authorize`, `authorize_task`, `verify_task_tokens`, confirmation info, grants, preflight (724 lines) |
| `security/authorization/` | `AuthorizationManager` pipeline, `AuthorizationRequest` (frozen), `ScopeContext`, `ManifestFacts`, `AuthorizationDecision` |
| `security/permissions/` | `PermissionRegistry` (14 declarations), validator, manifest-string map, `load_system_permissions` |
| `security/scopes/` | filesystem / network / device / generic scope evaluators |
| `security/risk/` | `CAPABILITY_RISK_REGISTRY`, `RiskClassifier` |
| `security/policies/` | combiner (deny overrides) + builtin policies + config rules |
| `security/consent/` | `ConsentManager`, grants, `binding.py` (`BOUND_PARAMETERS`), `limits.py` (scope ceilings) |
| `security/tokens/` | `auth.py` (passwords, JWT), `device_scope.py` (device JWT, route allow-list), `issuer.py` (task tokens) |
| `security/guards/` | `llm_guard.py` (`PromptGuard`), `stream_guard.py`, `plugin_guard.py` |
| `security/audit/` | `AuditLogger`, `AuditEventType`, in-memory repository |
| `security/remote_access.py` | `remote_access_denial` |
| `src/pai/api/middleware/auth.py` | `AuthMiddleware` (lives in the API module; it is the enforcement point for tokens) |

## Documents

| Document | ID | Scope | Design status | Implementation |
|---|---|---|---|---|
| [authorization_pipeline.md](authorization_pipeline.md) | PAI-SEC-001 | `SecurityManager.authorize`, decision flow, how `TaskManager` calls it | Approved (as built) | Implemented, Verified |
| [authentication_and_tokens.md](authentication_and_tokens.md) | PAI-SEC-002 | JWT secret rules, login token, device token, task tokens, `AuthMiddleware` | Approved (as built) | Implemented, Verified |
| [consent_and_approval_binding.md](consent_and_approval_binding.md) | PAI-SEC-003 | Scopes, grants, `BOUND_PARAMETERS`, `binding_too_broad`, `input_grant_scope` | Approved (as built) | Implemented, Verified |
| [risk_registry_and_policies.md](risk_registry_and_policies.md) | PAI-SEC-004 | Risk registry, classifier, policies, hard denies | Approved (as built) | Implemented (one dead deny list) |
| [permissions_and_scopes.md](permissions_and_scopes.md) | PAI-SEC-005 | Permission registry, manifest resolution, filesystem / network / device scopes | Approved (as built) | Partially implemented (network scope) |
| [prompt_and_plugin_guards.md](prompt_and_plugin_guards.md) | PAI-SEC-006 | `PromptGuard`, `StreamingSanitizer`, `PluginGuard` | Approved (as built) | `PromptGuard` Implemented; `PluginGuard` Not wired |
| [remote_access_rule.md](remote_access_rule.md) | PAI-SEC-007 | `remote_access_denial` and its callers | Approved (as built) | Implemented |
| [audit_log.md](audit_log.md) | PAI-SEC-008 | `AuditLogger`, event types, retention | Approved (as built) | Partially implemented (memory only) |
| [taint_and_untrusted_data.md](taint_and_untrusted_data.md) | PAI-SEC-009 | Security view of taint; design is in module 01 | Approved | Implemented (flag default off) |
| [admin_audit_log_screen.md](admin_audit_log_screen.md) | PAI-SEC-014 | Admin Audit log screen: who did what, filters, paging, export; the log is kept in the main database (ISS-0010) | Approved | Implemented |
| [two_factor.md](two_factor.md) | PAI-SEC-015 | Two-step verification: authenticator-app codes and recovery codes at sign-in, admin reset, admin requirement | Approved | Implemented |
| [registration_approval_and_invites.md](registration_approval_and_invites.md) | PAI-SEC-016 | Who may create an account: admin approval of new accounts and one-time invite codes, admin Registrations tab | Approved | Implemented |
| [admin_password_reset.md](admin_password_reset.md) | PAI-SEC-013 | Forgot password: one-time reset code issued by the admin, public `/auth/reset-password` | Approved | Implemented |

Device credentials and enrollment are designed in [module 03](../03_device_management/README.md) (see also
[remote_execution.md](../03_device_management/remote_execution.md)); the security-relevant parts (device JWT, route allow-list) are in
PAI-SEC-002 and not repeated.

## CLAUDE.md claim check (2026-12-11)

| Claim | Result | Evidence |
|---|---|---|
| JWT secret refused when missing, placeholder or under 32 chars | Confirmed | `src/pai/security/tokens/auth.py:70-82`, startup call `src/pai/server/application.py:39`; `tests/security/test_jwt_secret.py` |
| No default secret; unit tests read the env var on first use | Confirmed | `auth.py:91-95`; `test_jwt_secret.py` (no default, env var used, legacy variable ignored) |
| Token lifetime is `PAI_JWT_EXPIRES_MINUTES` (7 days), not the config value | Confirmed | `auth.py:43-45`, `auth.py:230` |
| Hard denies are only `SystemRestrictionsPolicy.BLOCKED` and CRITICAL risk | Contradicted in effect | `BLOCKED` (`policies/builtin/system_restrictions.py:14`) names `system.shutdown/format`, `security.disable`; none is a registrable permission (`PermissionRegistry`), so it can never match. Only CRITICAL (`risk_policy.py:9-10`, `system.execute`) denies |
| `shell.exec` asks every time (or once per session, pinned to the command) | Confirmed | HIGH in `risk/registry.py:8`; `BOUND_PARAMETERS` `consent/binding.py:83`; ceiling SESSION `consent/limits.py:26`; `tests/consent/test_shell_command_binding.py` |
| `shell.exec` cannot be scheduled | Confirmed | `src/pai/scheduler/validation.py:241-244` (any `BOUND_PARAMETERS` capability is denied) |
| Server refuses `binding_too_broad` and ignores a stored over-broad grant | Confirmed | `consent/manager.py:106-109` (create), `consent/manager.py:69` (find) |
| `input_grant_scope: once|session`, camera stays once-only | Confirmed | `config/models/security.py:74`, `policies/builtin/approval_policy.py:26-37`; `tests/consent/test_input_grant_scope.py` (2 tests skipped: "only meaningful when session grants exist") |
| `requires_confirmation` comes from the manifest, not LLM output | Confirmed | `ManifestFacts` built from `cap_spec.requireConfirmation` at `security/manager.py:292-296`; the planner never copies it from model JSON (only a `TODO` at `planning/goal_decomposer.py:927`); `TaskSpec` default False (`planning/models.py:66`) and a True there could only tighten |
| `decode_access_token` returns `None` for a device token | Confirmed | `auth.py:273-277`; `tests/security/test_device_enrollment.py` |
| `AuthMiddleware` lets a device token through only on `device_path_allowed` | Confirmed | `api/middleware/auth.py:98-109`, allow-list `tokens/device_scope.py:74-95` |
| `get_source_device_id` returns the token's device, not the header | Not checked here | Lives in the API module; only `request.state.device_scope` (set at `auth.py:135`) was read |
| Shell whitelist enforced at plan validation AND plugin invoke time | Partly confirmed | Plan time: `planning/goal_decomposer.py:889-890`. Invoke time is the device plugin (module 03). The server-side `PluginGuard._command_allowed` that claims to do it is never called (see issue S-1) |

## Known gaps (module level)

See the issue table in the audit report; the durable list is below.

- `PluginGuard.check` is dead code and would crash if called (`plugin_manager.lookup_capability` does not exist). Its trusted-device
  table is written by `POST /devices/{id}/trust` but gates nothing. See [prompt_and_plugin_guards.md](prompt_and_plugin_guards.md).
- The audit log is in memory, capped at 10 000 events, lost on restart. See [audit_log.md](audit_log.md).
- Plugin capabilities that declare the `network` permission are always denied (no code supplies `network_hosts`, and the scope needs a
  `url` parameter). Shipped example: `network.check` in `system_server`. See [permissions_and_scopes.md](permissions_and_scopes.md).
- Manifest permissions name a resource only; the action is the first registered one (`filesystem` always means `read`). Risk for
  write-capable plugin capabilities relies on the static registry knowing the capability id. See PAI-SEC-005.
- `SystemRestrictionsPolicy.BLOCKED` is unreachable. See PAI-SEC-004.
- `src/pai/security/README.md` is stale (calls the package a "starter", shows an API that no longer matches); not rewritten here.
- `manager.py` has duplicate and unused imports and a commented-out block in `tasks/manager.py:608-638` (technical debt).

## Related ADRs

[ADR-0004](../99_architecture_decisions/ADR-0004-fan-out-security-settings.md) (fan-out limits as owner-decided security settings; Proposed).
No ADR yet records the decisions below; they are as-built and should get one if they change: shell is HIGH not hard-denied; remote access
is per device and off by default; device credentials are not login tokens.

## Tests

`tests/security` (13 files) and `tests/consent` (7 test files plus `consent_kit.py`): 153 passed, 2 skipped on 2026-12-11. Command:
`.venv/bin/python -m pytest tests/security tests/consent -q -p no:cacheprovider`. Remote-access, audit and `PromptGuard` stream tests live
partly elsewhere (`tests/voice`, `tests/chat`, `tests/server`, `tests/plugins`); they were not run for this audit.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Audited: nine feature documents, claim check, gap list |
| 2026-12-16 | 1.1 | PAI-SEC-013 admin-issued password reset codes |
| 2026-12-17 | 1.2 | PAI-SEC-014 admin Audit log screen |
| 2026-12-17 | 1.3 | PAI-SEC-014 1.1 / PAI-SEC-008 1.1: durable audit log (ISS-0010) |
| 2026-12-17 | 1.4 | PAI-SEC-015 two-step verification |
| 2026-12-23 | 1.5 | PAI-SEC-016 registration approval and invite codes |

## Deep audit 2026-12-11

- [authorization_matrix_results.md](authorization_matrix_results.md) (PAI-SEC-010): dynamic authorization matrix and adversarial pipeline results
- [ci_security_scanning.md](ci_security_scanning.md) (PAI-SEC-012): gitleaks, bandit, pip-audit as CI ratchets
- [security_code_sweep.md](security_code_sweep.md) (PAI-SEC-011): dangerous-call sweep, SSRF, uploads, JWT, CORS, secret files
