# Risk Registry and Policies

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-004 |
| Title | Static risk registry, risk classifier and built-in policies |
| Module | [08 Security](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (with one unreachable deny list) |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-15 |
| Version | 1.2 |
| Related Documents | [authorization_pipeline.md](authorization_pipeline.md), [consent_and_approval_binding.md](consent_and_approval_binding.md), [permissions_and_scopes.md](permissions_and_scopes.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/risk/registry.py`, `risk/classifier.py`, `policies/` (`combining.py`, `evaluator.py`, `repository.py`, `rules.py`, `builtin/*`), `config/models/security.py` |

## 2. Problem Statement

Risk and hard limits must not be something a manifest, plan or model can talk its way around.

## 3. Goals and Non-Goals

### Goals
- Risk from a static registry and the permission declaration, never from planner output.
- Deny overrides approval overrides allow; with no allow, deny.
- Optional config roles and rules layered on top.

### Non-Goals
- Per-parameter risk (for example "`rm -rf` is riskier than `ls`"): shell risk is one level; the per-command defence is binding (PAI-SEC-003).

## 4. Current Implementation

### Risk
- `CAPABILITY_RISK_REGISTRY` (`risk/registry.py:5-109`): about 80 capability ids. Highlights: `shell.exec`, `transfer.send/stage`, `files.write/delete/extract`,
  `process.kill`, `docker.start/stop/restart`, `camera.stream`, `device.control`, `document.generate_*` are HIGH; `system.execute` is CRITICAL; unlisted
  capabilities default to MEDIUM in `classify_risk` (112-121).
- `RiskClassifier.classify` (`classifier.py:17-32`): registry by permission name, then by capability id, then the permission declaration's risk,
  else HIGH. Any request whose action is write, execute or control is raised to at least HIGH.
- `tests/security/test_builtin_safety_consistency.py` requires every asking built-in to have a registry entry.
- Every built-in outside `maps` and `web_search` has an explicit entry (ISS-0352, 2026-12-15): the 40 that read `DEFAULT_RISK` were
  written out at exactly that level (all MEDIUM). `tests/security/test_builtin_risk_entries.py` keeps a snapshot of the level
  `classify_risk` derived for every built-in BEFORE the entries were added and fails when an entry or a derived level differs from it,
  so an explicit entry can never quietly lower a built-in. The 17 `maps` / `web_search` capabilities still read the default.
- Effect of the new entries: none on authorization (built-ins carry no manifest permissions, so `RiskClassifier` never sees them, and
  no device manifest uses these ids) or on planning (`foreach` / `stage_first` already read MEDIUM through `classify_risk`). The one
  visible difference: `confirmation_info_for` takes max(manifest, registry), so when one of these built-ins asks (for example a
  tainted `notes.create`) the dialog's risk badge reads MEDIUM instead of LOW; the allowed scopes are the same (LOW and MEDIUM both
  allow `always`; taint still forces `once`).
- Risk shown to the user is the max of manifest, registry and pipeline (see PAI-SEC-003).

### Policies (`policies/repository.py:18-30`), lower priority number runs first, all results combined
| Policy | Priority | Effect |
|---|---|---|
| `RolePolicy` (only when `authorization.enabled`) | 5 | DENY when no role of the user grants the action's verb; unknown action denies. Roles come from `ScopeContext.user_roles`, else `default_role` |
| `SystemRestrictionsPolicy` | 0 | DENY for `BLOCKED` |
| `RiskPolicy` | 20 | CRITICAL: DENY; HIGH: APPROVAL_REQUIRED |
| `OriginPolicy` | 25 | any non-`user_direct` origin (agent, scheduled, plugin, voice) with write/create/update/delete/execute/control/share/manage: APPROVAL_REQUIRED |
| `ApprovalPolicy` | 30 | APPROVAL_REQUIRED for camera/input control (always-approve set) or when consent says approval required |
| `RulePolicy` (config `authorization.rules`) | rule priority, default 50 | rule effect when every populated field matches (permissions, capabilities, plugins, origins, roles, devices, users, `min_risk`) |
| `DefaultDenyPolicy` | 10000 | ALLOW only with an active consent record; otherwise APPROVAL_REQUIRED |

`PolicyCombiner` (`combining.py`): any DENY wins, else any APPROVAL_REQUIRED, else any ALLOW, else DENY "No policy allowed this request".
A policy that raises becomes a DENY (`evaluator.py:13-14`). `approved=True` converts only APPROVAL_REQUIRED (`authorization/manager.py:59-61`).

### Hard denies (what actually denies unconditionally)
- CRITICAL risk: `RiskPolicy` (`risk_policy.py:9-10`). In practice `system.execute` (registry and permission declaration both CRITICAL). `tests/security/test_security.py::test_critical_action_denied`.
- `SystemRestrictionsPolicy.BLOCKED = {"system.shutdown", "system.format", "security.disable"}` (`system_restrictions.py:14`) is compared with `req.action` and
  `req.permission`. `PermissionRegistry.register` accepts only names whose resource is a `PermissionResource` and whose action is a
  `PermissionAction`; `shutdown`, `format` and `disable` are not actions and `security` is not a resource, so no request can carry these names.
  Checked 2026-12-11: none of the three is in the default registry, and `BLOCKED_RESOURCE_ACTIONS` is empty. The set is currently inert.
  CLAUDE.md's "hard denies are only BLOCKED and CRITICAL" is therefore true in code but only CRITICAL has an effect.
- Shell is intentionally not hard-denied (docstring `system_restrictions.py:9-11`).

### Limitations and known issues
- The risk registry mixes capability ids and permission names (`network.request`, `device.control`, `system.execute`); a typo in a capability id silently falls to the default.
- Unregistered third-party capabilities default to MEDIUM; the permission declaration can raise but not lower it, except the action rule.
- `OriginPolicy` uses the request action, which for manifest-resolved permissions is the first registered one (PAI-SEC-005), so a third-party write capability on `filesystem` is seen as `read` and is not raised by the origin rule or the action-based risk bump.

## 5. Proposed Design

None.

## 6. Design Alternatives

Hard-deny shell (the earlier design, per the `SystemRestrictionsPolicy` docstring) was replaced by HIGH risk plus per-command binding so legitimate use is possible.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Registry, classifier, built-in policies | Done | `risk/`, `policies/` |
| 2 | Make `BLOCKED` reachable or delete it | Not started | `system_restrictions.py:14` |
| 3 | Test that every registry key is a real capability or permission | Not started | none |

## 8. Implementation Status

Implemented. Verified by `tests/security/test_security.py` (critical denied, shell asks every time with a standing consent, camera approval),
`tests/security/test_builtin_safety_consistency.py` (4), `tests/consent/test_scopes.py`; 153 passed, 2 skipped (2026-12-11). No test exercises
`SystemRestrictionsPolicy.BLOCKED` with a matching request.

## 9. Testing and Validation

Acceptance: CRITICAL denies even with `approved=True` (`tests/consent/test_scopes.py` asserts `danger.exec` stays denied under `pre_approved`).

## 10. Known Limitations and Future Work

- `maps` and `web_search` built-ins still have no explicit entry (ISS-0352, left for the change that edits those families).

Decide whether `BLOCKED` should be wired to real capability ids (for example match `req.capability`) or removed.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-15 | 1.1 | Explicit MEDIUM entries for 40 built-ins at their derived level, snapshot test `test_builtin_risk_entries.py` | ISS-0352 |
| 2026-12-15 | 1.2 | Explicit MEDIUM entries for the 17 `maps` / `web_search` built-ins (`maps.*`, `web.search*`, `research.search_*`) at their derived level; every built-in now has an entry | ISS-0352 closed |

## 12. References

`CLAUDE.md` "Security Notes".

## Deep audit 2026-12-11

- **ISS-0011 CONFIRMED (run).** Registry order gives `filesystem` -> `filesystem.read` (low) and `notifications` -> `notifications.send`. A third-party capability declaring `filesystem` and writing files is classified as a read by the pipeline; only the static `CAPABILITY_RISK_REGISTRY` entry (by capability id, e.g. `files.write` HIGH) and the manifest's own `risk` raise it (`confirmation_info_for` takes the max). It still asks when the manifest says `requireConfirmation`.
- **ISS-0012 CONFIRMED (run).** `SystemRestrictionsPolicy.BLOCKED = {system.shutdown, security.disable, system.format}`; none is a registered permission, so the policy never fires. The actual hard deny of CRITICAL operations is `RiskPolicy` ("Critical-risk operation blocked", run for a `system.execute` capability, even with `approved=True`). CLAUDE.md's wording ("Hard denies are now only SystemRestrictionsPolicy.BLOCKED and CRITICAL-risk actions") should read "CRITICAL-risk permissions (RiskPolicy)". See [authorization_pipeline.md](authorization_pipeline.md) for the no-permission CRITICAL gap.

## Change 2026-12-22 (low-severity batch)

ISS-0012: `SystemRestrictionsPolicy.BLOCKED` is empty; CRITICAL-risk actions are the hard denies.
