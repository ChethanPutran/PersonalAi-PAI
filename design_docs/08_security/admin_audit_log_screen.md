# Admin Audit Log Screen

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-014 |
| Title | Admin Audit log screen: read the security audit log in the admin panel |
| Module | [08 Security](README.md) |
| Status | Approved |
| Implementation status | Implemented (read side over the in-memory store) |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-17 / 2026-12-17 |
| Version | 1.0 |
| Related Documents | [audit_log.md](audit_log.md) (PAI-SEC-008, the log itself), [../13_frontend/ui_redesign.md](../13_frontend/ui_redesign.md) (PAI-FE-011, board AdminAudit), [../07_observability/README.md](../07_observability/README.md) |
| Related ADRs | none |
| Implementation References | `src/pai/security/audit/view.py`, `src/pai/api/routes/admin_audit.py`, `src/pai/api/routes/system.py` (`_admin_audit`), `src/pai/api/admin/static/js/views/audit.js`, `src/pai/api/admin/static/js/audit_model.js`, `src/pai/api/admin/static/css/quiet_audit.css` |

## 2. Problem Statement

The security audit log (PAI-SEC-008) recorded approvals, denials, switch changes and admin actions, but nobody could
read it: there was no route and no screen, only the admin Events tab's live stream of a subset (`audit_bridge.py`),
which forgets everything once the page is closed. The redesign's AdminAudit board (PAI-FE-011 phase 8) shows "every
change made from the admin panel, newest first". Several admin changes (creating, changing and deleting accounts,
deleting devices, switching a user's plugin) were not even recorded.

## 3. Goals and Non-Goals

### Goals
- An admin-only, read-only screen over the existing log: who did what to what, when, with the outcome.
- Filters by kind (the board's Users / Devices / Plugins / Settings, plus Access and Runs), outcome, event type,
  account, time range and text; paging; newest first; a JSON export of the matching rows.
- Record the admin changes the board lists that were missing.
- Say plainly on the screen that the log lives in memory and is cleared on restart.

### Non-Goals
- Persistence, retention settings or tamper evidence: the store stays `InMemoryAuditRepository` (ISS-0010 stays open).
- A user-facing view of one's own audit trail.
- Alerts on audit events (board AdminAlerts, ISS-0369).

## 4. Current Implementation

- **Read model** (`security/audit/view.py`, pure): `to_row(event, names)` turns an `AuditEvent` into an `AuditRow`
  (`at`, `type`, `category` (`AuditCategory`), `outcome` (`allowed|denied|none` from the event's effect), `routine`,
  `actor_id` + `actor` e-mail, `action` label, `target` / `target_kind` / `target_id`, `reason`, ids, `details`).
  - Labels: one per `AuditEventType`; admin actions (`ADMIN_ACTION` with `metadata.action`) have their own table
    ("Created user", "Disabled plugin", "Deleted device", "Updated settings"...), unknown ones are humanised.
  - Target: the account (`metadata.target_user`, "web_search for priya@..." for a per-account plugin switch), else the
    plugin, the device (name when known), the changed settings, the capability, the task.
  - `details`: the event's SCALAR metadata only (an authorization's redacted request is a mapping and is dropped), minus
    any key that looks like a secret (`pass`, `secret`, `token`, `api_key`, `credential`, `hash`, `cookie`,
    `authorization`); strings cut at 300 characters. Nothing is added that the event did not hold.
  - Routine bookkeeping (`execution_started|completed`, `policy_matched`, `authorization_allowed`, allowed
    `authorization`, `approval_requested`, `consent_auto_approved`, `preflight_decision`) is hidden unless asked for.
  - `query_rows(events, AuditQuery, names, offset, limit, capacity)` filters (category, outcome, type, account as actor
    OR target, since / until (a time without a zone is UTC), text), pages newest first, and counts rows per category
    under every filter but the category (the segment counts). The page says `kept`, `capacity`, `oldest_at` and
    `persisted: false`.
- **Routes** (`api/routes/admin_audit.py`, mounted with the admin router, admin only: 401 without a token, 403 for a
  non-admin): `GET /api/v1/admin/audit` (`limit` 1..200, default 50; `offset`) -> `AuditPage`;
  `GET /api/v1/admin/audit/export` -> the same page with every matching row (at most 10 000, the store's size) as a
  JSON attachment. E-mails and device names come from the users and devices tables (a failure leaves ids).
- **Newly recorded admin changes** (`system.py` `_admin_audit` -> `AdminService.audit`): `user_create` (target, is_admin),
  `user_update` (target, which fields changed: email / password / is_admin; never the values except is_admin),
  `user_delete`, `device_disconnect`, `device_delete`, `user_plugin_enable|disable|delete` (target, plugin),
  `credits_set` (balance), `credits_clear`. Settings saves and reloads, usage limits, password reset codes and cloud
  server changes were already recorded.
- **Screen** (`js/views/audit.js`, nav "Audit log" under Manage after Settings, icon `clipboard`): segments with counts,
  search, outcome, "Show routine checks", a When / Who / Action / Target table (When as "Today 14:52"), a row opens its
  details, Newer / Older paging, Export, and the memory note ("Kept in the server's memory: N of at most 10,000 events
  since ... A restart clears it"). Quiet look in `css/quiet_audit.css` (Export in the top bar, pill segments, one card
  table; below 720 px each row stacks When / Who over Action and Target); HUD layout rules in `views.css`.

### Limitations and known issues
- In memory only: a restart empties the log and the oldest events drop once 10 000 are kept (ISS-0010).
- Device names exist only for devices still registered; a deleted device shows its id.
- `AuditEvent.timestamp` is the server's UTC time; the screen shows it in the browser's time zone.

## 5. Proposed Design

As built (section 4). A durable repository (database table with retention) would slot in behind the same
`repository.events` read without changing the screen.

## 6. Design Alternatives

- Reading the loguru log file: lines are free text, not filterable, and may rotate away; rejected.
- Persisting the log first: the larger change (schema, retention, migration); the owner asked for the screen over the
  existing log now, persistence later.
- Filtering in the browser: would ship up to 10 000 events with every visit; the server filters and pages instead.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Read model: rows, labels, categories, filters, paging | Done | `security/audit/view.py` |
| 2 | Admin routes (page + export) | Done | `routes/admin_audit.py`, `server/application.py` |
| 3 | Record the missing admin changes | Done | `routes/system.py` |
| 4 | Admin screen, quiet + HUD | Done | `views/audit.js`, `audit_model.js`, `quiet_audit.css`, `views.css` |
| 5 | Durable store | Not started | ISS-0010 |

## 8. Implementation Status

Implemented 2026-12-17 (branch feat/admin-audit-log).

## 9. Testing and Validation

- `tests/security/test_audit_view.py`: board-style labels and targets (plugin for an account, device names, limits),
  outcomes, routine hiding, secret-looking and non-scalar metadata dropped, filters, paging, per-category counts,
  naive and aware times, empty log.
- `tests/admin/test_admin_audit_api.py` (real app): 401 / 403 for the page and the export; creating and changing an
  account is recorded and shown newest first with the admin's e-mail and the target, never the password; deleting it
  keeps the id; filters by text, outcome, type, category, time and routine; paging; `limit` over 200 is 422; secrets
  and raw requests never reach a row; the export is an attachment with every matching row.
- `node --test tests/admin/js/audit_model.test.mjs`: segments, parameters, counts, who / target text, chips, range,
  memory note, detail rows, export name.

## 10. Known Limitations and Future Work

Persistence and retention (ISS-0010). Alerts, backups and two-step verification boards wait for their own backends (ISS-0369).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-17 | 1.0 | Initial document | Admin redesign phase 8: the AdminAudit board over the existing log |

## 12. References

`CLAUDE.md` Security Notes ("All authorization decisions are written to the audit log, which is in memory only").
