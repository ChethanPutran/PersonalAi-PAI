# Admin Panel

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-003 |
| Title | Admin console: static SPA, admin API, history, event stream |
| Module | [09 API and server](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/admin` Python tests (included in 297 passed / 1 env failure) and `node --test tests/admin/js/*.test.mjs` (140 tests, 134 pass, 0 fail) on 2026-12-11 |
| Owner | API / server |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.5 |
| Related Documents | [api_routes_and_middleware.md](api_routes_and_middleware.md), [authorization_review.md](authorization_review.md), [../07_observability/README.md](../07_observability/README.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/api/admin/` (`service.py`, `history.py`, `events.py`, `demos.py`, `models.py`, `static_app.py`, `audit_bridge.py`, `test_capabilities.py`, `static/`), `src/pai/api/routes/{admin,system,observability,admin_ai}.py` |

## 2. Problem Statement

Operators need a console to see tasks/DAGs/traces/devices/users, change settings, kill runs and test models, without a second deployment.

## 3. Goals and Non-Goals

Goals: admin-only, re-checked against the DB; strict CSP; no CDN. Non-goals: multi-tenant admin roles (one boolean `is_admin`).

## 4. Current Implementation

### 4.1 Pages and assets
- `GET /api/v1/system/admin` (public shell, `routes/system.py:593`): serves `static/index.html` with `Content-Security-Policy` (default-src none, script/style self, connect-src self, frame-ancestors none), `X-Frame-Options: DENY`, `nosniff`. If `admin.enabled` is false it answers 404 with a line saying how to turn the panel on. The previous single-file page (`/system/admin/legacy`) was removed (ISS-0459).
- `/admin/static/*` (`AdminStaticFiles`, mounted only when `admin.enabled`; public prefix in the middleware): per-file CSP, `Cache-Control: no-cache`. Only `terminal.html` gets `style-src 'unsafe-inline'` (xterm.js). Contents: `index.html`, `terminal.html`, `css/` (9), `fonts/` (OFL licenced), `js/` (~35 ES modules + `views/` 18), `vendor/` (xterm).
- The shell holds no data; every API call needs a bearer token. The SPA keeps the token in `localStorage` (`static/js/api.js:6-29`), although the file's header comment says "memory + sessionStorage only" (stale comment). A script injection on an admin-origin page would therefore read it; CSP (no inline script) is the mitigation.
- `/theme/*` (home router) serves 8 whitelisted fonts/CSS to the public site, independent of `admin.enabled`.

### 4.2 Admin API
- `admin.py` (`/api/v1/admin`, 27 routes, mounted only if `admin.enabled`): router-level `Depends(get_current_admin)`; overview, system resources, providers, database health (`Database.health()`), capabilities, active tasks, DAG list/detail/kill, task pause/resume/retry/kill, `run/goal|dag|demo/{kind}`, `test/llm`, `test/llm/run`, `test/stt|tts|voice-status`, events SSE and `events/history`. Mutations are audited with the admin id (`audit_bridge.py`); `AdminService` raises `AdminError(status, message, issues)` translated by `_fail`.
- `system.py` (30 admin routes): users CRUD, per-user usage limits, devices, plugin toggles, tasks, LLM usage/credits, `/system/models`, `GET/PUT /system/settings`, `POST /system/reload`, `POST /system/actions/execute` (runs a capability as any `user_id` via `orchestrator.execute_action`: admin authority, goes through authorization).
- `observability.py` (9) traces/graph/diagnose/replay/export; `admin_ai.py` (1) "Ask AI" SSE.
- `get_current_admin` = `get_current_user` + `user_is_admin(session, user_id)` (DB read each call).

### 4.3 History and events
`AdminHistory` writes append-only JSONL per UTC day (`events-YYYY-MM-DD.jsonl`, `dags-...`) under `admin.history_dir`, pruned after `history_retention_days` (7; `config/reload.py` can change it live), writes never raise. `AdminEventStream` subscribes to the bus with a bounded queue (1000). `AdminService.aclose()` runs in shutdown (5 s).

### 4.4 Test capabilities
`admin.test.*` (sleep/echo/fail/stream) registered only if `admin.test_capabilities` or `PAI_ADMIN_TEST_CAPABILITIES` is true (default off), via `test_capabilities.py`; gate tested in `tests/admin/test_admin_tools_and_gating.py`.

## 5. Status with evidence

Confirmed: admin routes require the admin dependency (route inventory: `admin` 27/27, `observability` 9/9, `admin_ai` 1/1, `system` 30 of 35, rest public shell/health/info/status). `tests/admin/test_admin_api.py`, `test_admin_history.py`, `test_settings_admin.py`, `test_reload.py`, `test_existing_admin_page.py`, `test_admin_server_http.py` passed.

## 6. Known Limitations

- `/system/info` and `/system/status` require only a login (device counts, plugin and executor summaries visible to any user): F4.
- Admin SPA token in `localStorage`; no idle timeout (token lives 7 days).
- `POST /system/actions/execute` and the admin "run goal" let an admin act as any user: intended, but the admin identity is only in the audit entry; audit log is in memory (ISS-0010).
- Demoting yourself / the last admin is allowed (`admin_update_user`: no guard), as is promoting by `PAI_ADMIN_EMAILS` at next login.
- With `admin.enabled: false` the `/admin/*` API and static assets are not mounted, but all `/system/*` admin routes remain.
- Test gaps: no test that every `/system/*` and `/admin/*` route rejects a non-admin (only a sample); `test_admin_ai_live.py` is live-only and not run.

## 7. Tests

`tests/admin/*.py` (28 files incl. helpers), `tests/admin/js/*.test.mjs`, `tests/admin/browser/` (not run). Commands and results in the [README](README.md).

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial audit document | Design documentation pass |
| 2026-12-11 | 1.1 | Plugins tab: dev-only Plugin Lab (row click opens manifest viewer, manual test, LLM test); `overview.dev_tools_enabled`; see [PAI-PLG-014](../02_plugin_system/admin_plugin_lab.md) | New feature |
| 2026-12-29 | 1.2 | Long lists (Tasks, Events, Plugins, Audit log, Alerts) fit the window: `page fit` / `fit-card` / `fit-scroll` in `css/views.css`, only the rows scroll and the head stays (phones keep one scrolling page). Resources: cards of different heights flow into two balanced columns, Providers takes the full width so its Probe column shows. The legacy page and its menu entry are gone. | ISS-0459 |
| 2026-12-29 | 1.3 | Closing a row of the trace tree closes all its children too (`toggleBranch`), and its triangle sits beside the row, after the indent | ISS-0460 |
| 2026-12-29 | 1.4 | Pages load their scripts and styles from `/admin/static/v/<version>/...` (`static_app.version_assets`): the version changes with any file, so no browser, proxy or CDN cache can hand out old files after an update. A tab open during a deploy reloads itself once when a new view cannot link to its old modules (`js/stale_page.js`) | ISS-0463 |
| 2026-12-29 | 1.5 | The Traces list uses the same `fit` layout as Tasks: the filter bar and the column heads stay, only the rows scroll; back from a trace the list is where it was | ISS-0469 |
| 2026-12-30 | 1.5.1 | The admin policy allows `media-src blob:` (ISS-0509) | Voice samples and the speech test could not be played |

## Deep audit 2026-12-11

**ISS-0100 CONFIRMED for headers:** `GET /` and `GET /api/v1/account/settings` carry no `Content-Security-Policy`, `X-Frame-Options` or `X-Content-Type-Options` (run). The XSS content of the pages was not reviewed. Admin-only routes: all 76 returned 403 to a normal user (run).
