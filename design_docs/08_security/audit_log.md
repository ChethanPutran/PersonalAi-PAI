# Audit Log

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-008 |
| Title | Security audit log |
| Module | [08 Security](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially implemented (in-memory store only) |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [admin_audit_log_screen.md](admin_audit_log_screen.md) (PAI-SEC-014, the admin screen that reads this log), [authorization_pipeline.md](authorization_pipeline.md), [consent_and_approval_binding.md](consent_and_approval_binding.md), [../07_observability/README.md](../07_observability/README.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/audit/logger.py`, `audit/models.py`, `audit/repository.py`, `src/pai/api/admin/audit_bridge.py`, `src/pai/app_context.py:264` |

## 2. Problem Statement

Every allow, deny, approval and security-relevant switch change needs a record that does not contain secrets and that an admin can read.

## 3. Goals and Non-Goals

### Goals
- Record authorization outcomes, consent events, execution start/finish/failure, switch changes, terminal and channel opens, schedule events.
- Never store raw parameters or typed content.

### Non-Goals
- Tamper-evidence or long-term retention (not provided today).

## 4. Current Implementation

- `AuditLogger` (`logger.py`) builds an `AuditEvent` (frozen dataclass, `models.py:71-91`), appends it to its repository, logs one line, and calls listeners (exceptions swallowed, 83-87).
  Methods: `record`, `log(request, decision)` (pipeline outcome with a redacted request view), `consent_event`, `authorization`, `execution_started/completed/failed`.
- `AuditEventType` lists about 50 types (authorization, consent, schedule, remote install, terminal, channel, managed server, usage limit, updates...). Several are never emitted in the code
  read here (for example `PLUGIN_TRUST_CHANGED`, `PERMISSION_GRANTED`, `APPROVAL_*`); not checked exhaustively.
- Redaction: `request.redact` blanks values whose key matches token, password, secret, api key, authorization, credential, cookie, private key, **body, message, content, text, prompt**
  (`authorization/request.py:59-76`); pipeline events store only that redacted view (`logger.py:110-111`). Consent events carry scope, binding and grant id, never parameter values.
- Storage: `InMemoryAuditRepository`, bounded to 10 000 events, oldest dropped (`repository.py:1-17`). Nothing else is wired as the repository in `build_authorization_manager`
  (`security/manager.py:92`). A listener (`attach_audit_bridge`, `app_context.py:264`) publishes events to the event bus for the admin Events tab.
- Calls with `dry_run=True` write nothing (`manager.py:231-233`, `authorization/manager.py:26-28`).
- `PluginGuard` has its own database table `PluginAuditModel`, but the guard is not called (PAI-SEC-006).
- Failures to write are not surfaced: `record` has no try/except around `repository.append`, but the in-memory append cannot fail.

### Limitations and known issues
- Not durable: restart loses the log; at most the last 10 000 events exist. The module README of `src/pai/security` already warns of this; an operator relying on it for forensics would be misled.
- `AuditEvent.timestamp` uses `pai.memory.models.utc_now` (an import from the memory module into security, a layering oddity).
- Dry-run decisions (preview, preflight) are not audited by design, but `preflight` itself writes a `PREFLIGHT_DECISION` event (`manager.py:665-671`).
- `record()` fills `subject`, `action`, `resource` from user, capability and plugin, so those fields mean different things than in `log()`.

## 5. Proposed Design

None.

## 6. Design Alternatives

A DB-backed repository behind the same `append/query` interface (the logger comments say "later"). Not implemented.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | In-memory bounded log with listeners | Done | `audit/` |
| 2 | Durable repository (DB or JSONL) | Not started | `audit/repository.py` |
| 3 | Test that no event type carries raw parameters | Partly | `tests/security/test_security.py::test_audit_dict_redacts_sensitive_values`, `test_decision_is_audited_without_secrets` |

## 8. Implementation Status

Partially implemented. Verified: redaction and audit-without-secrets tests (`tests/security/test_security.py`), consent audit events (`tests/consent/test_scopes.py` reads `audit_logger.repository.events`); 153 passed, 2 skipped on 2026-12-11.

## 9. Testing and Validation

Acceptance for durability does not exist yet. Add a restart test once a durable repository exists.

## 10. Known Limitations and Future Work

See section 4. Also consider an ADR for the retention period and who may read the log.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

## 12. References

`src/pai/security/README.md` ("default consent and audit stores are in-memory").

## Deep audit 2026-12-11

**ISS-0010 CONFIRMED by reading** (`security/audit/repository.py:5-25`: `InMemoryAuditRepository`, `MAX_EVENTS = 10_000`, trimmed from the front, lost on restart). The matrix run
exercised audit writes (denials, once-approvals, grants) but no durable sink exists; "all authorization decisions are written to the audit log" holds only for the process lifetime.
