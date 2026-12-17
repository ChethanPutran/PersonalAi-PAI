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
| Version | 1.1 |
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
- Say plainly on the screen how long events are kept (1.1: in the database for `retention_days`; 1.0 said the log
  lived in memory and was cleared on restart).

### Non-Goals
- Tamper evidence (signing or hash-chaining rows) and off-site copies. (1.0 also left out persistence and retention;
  1.1 added them, ISS-0010.)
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
  details, Newer / Older paging, Export, and the note under the table: "N events since <oldest>. Each event is kept
  for 90 days, then deleted." (with `persist: false` it is still the 1.0 memory note, "... A restart clears it"). Quiet look in `css/quiet_audit.css` (Export in the top bar, pill segments, one card
  table; below 760 px the shared one-card-per-row phone pattern); HUD layout rules in `views.css`.
- **Durable store (1.1, ISS-0010)** (`security/audit/db_repository.py`, table `audit_events` in the main database,
  `storage/models.AuditEventModel`, created by `create_all` on SQLite and PostgreSQL; indexes on `at`,
  `(category, at)`, `type`, `actor_id`, `target_id`). Config `security.audit`: `persist` (default true),
  `retention_days` (default 90, 1..3650), `flush_seconds` (default 1.0).
  - `app_context` swaps the `AuditLogger`'s repository for a `DbAuditRepository` that wraps the old in-memory one as
    its RECENT view: `append` stays synchronous and never touches the database (memory + a pending list), so no
    request waits on an audit write; `events` / `query` still read memory.
  - A background task (`audit-log-writer`, started after the database in the lifespan, stopped and flushed before the
    database closes, 5 s budget) writes pending events in batches of 500 every `flush_seconds` and prunes rows older
    than `retention_days` once a day. A database error is logged, the batch stays pending for the next try
    (`last_error`) and the memory copy is untouched; past 50 000 pending events the oldest pending ones are dropped from
    the queue only (`dropped`, one warning).
  - Each row stores the event's own fields, the derived `category` / `outcome` / `routine` / `actor_id` / `target_id`
    the screen filters on, a lowercased `search` text (action, target, reason, type, ids; 2000 characters) and the same
    scalar, secret-free `details` the screen shows (`view.details_of`). An authorization's raw request is never stored.
  - `DbAuditRepository.page` (flushes first, then SQL): the same filters as `query_rows` (text also matches the ids
    whose e-mail or device name contains it, resolved at read time), per-category counts with one GROUP BY, newest
    first (`at`, then id), `kept` = rows stored, `oldest_at`, `persisted: true`, `capacity: null`, `retention_days`.
    The route falls back to the in-memory view if the database read fails.

### Limitations and known issues
- Events recorded in the last `flush_seconds` before a crash (not a clean stop) are lost; a clean stop writes them.
- Names are resolved at read time, so a renamed account shows its new e-mail on old rows; a deleted one shows its id.
- Rows are not tamper-evident: anyone with database access can change them.
- Device names exist only for devices still registered; a deleted device shows its id.
- `AuditEvent.timestamp` is the server's UTC time; the screen shows it in the browser's time zone.

## 5. Proposed Design

As built (section 4). 1.1 put the database table behind the same `AuditLogger.record` call: no caller changed, and
the screen reads the table through `page()`.

## 6. Design Alternatives

- Reading the loguru log file: lines are free text, not filterable, and may rotate away; rejected.
- Persisting the log first: the larger change (schema, retention, migration); the owner asked for the screen over the
  existing log first, persistence as the next change (1.1).
- Writing each event to the database inside `record()`: every authorization would wait on an INSERT (and fail with
  the database); rejected for the batched background writer.
- A separate SQLite file for the audit log: one more file to back up and no PostgreSQL; the main database already has
  backups and an admin view.
- Filtering in the browser: would ship up to 10 000 events with every visit; the server filters and pages instead.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Read model: rows, labels, categories, filters, paging | Done | `security/audit/view.py` |
| 2 | Admin routes (page + export) | Done | `routes/admin_audit.py`, `server/application.py` |
| 3 | Record the missing admin changes | Done | `routes/system.py` |
| 4 | Admin screen, quiet + HUD | Done | `views/audit.js`, `audit_model.js`, `quiet_audit.css`, `views.css` |
| 5 | Durable store, retention, daily prune | Done (1.1) | `security/audit/db_repository.py`, ISS-0010 |

## 8. Implementation Status

Implemented 2026-12-17 (branch feat/admin-audit-log, PR #475); durable store 2026-12-17 (branch
feat/audit-log-persistence).

## 9. Testing and Validation

- `tests/security/test_audit_view.py`: board-style labels and targets (plugin for an account, device names, limits),
  outcomes, routine hiding, secret-looking and non-scalar metadata dropped, filters, paging, per-category counts,
  naive and aware times, empty log.
- `tests/admin/test_admin_audit_api.py` (real app): 401 / 403 for the page and the export; creating and changing an
  account is recorded and shown newest first with the admin's e-mail and the target, never the password; deleting it
  keeps the id; filters by text, outcome, type, category, time and routine; paging; `limit` over 200 is 422; secrets
  and raw requests never reach a row; the export is an attachment with every matching row.
- `node --test tests/admin/js/audit_model.test.mjs`: segments, parameters, counts, who / target text, chips, range,
  memory and retention notes, detail rows, export name.
- `tests/security/test_audit_db_repository.py` (SQLite): `append` only queues, `flush` writes; eleven filter
  combinations give the same page from the table as `query_rows` from memory; paging newest first; a new repository
  over the same database (a restart) still shows the events; a database failure keeps events pending and in memory
  and the next flush writes them; the pending cap drops from the queue only; rows older than the retention are pruned;
  no secret or raw request is stored; the background writer flushes and `stop()` writes the rest.
- `tests/storage/test_postgres_container.py::test_the_audit_log_is_written_read_and_pruned_on_postgresql`: the same
  on PostgreSQL 16 in Docker (skipped without Docker).
- `tests/admin/test_admin_audit_api.py`: the page says `persisted: true`, `retention_days: 90`; an event survives a
  fresh repository over the app's database.

## 10. Known Limitations and Future Work

Tamper evidence for stored rows. Alerts, backups and two-step verification boards wait for their own backends (ISS-0369).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-17 | 1.0 | Initial document | Admin redesign phase 8: the AdminAudit board over the existing log |
| 2026-12-17 | 1.1 | Durable store in the main database, `security.audit` retention and daily prune, route reads the table, note says how long events are kept | ISS-0010 |

## 12. References

`CLAUDE.md` Security Notes (the audit log line, updated in 1.1).
