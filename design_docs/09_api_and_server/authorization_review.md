# API Authorization Review

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-006 |
| Title | Authorization audit of the HTTP/WS surface: findings register |
| Module | [09 API and server](README.md) |
| Status | Audit record (not a design) |
| Implementation status | n/a: findings are open unless stated. Evidence is code reading plus a generated route inventory; no live exploit was run |
| Owner | API / server, with security |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [api_routes_and_middleware.md](api_routes_and_middleware.md), [user_accounts_and_settings.md](user_accounts_and_settings.md), [admin_panel.md](admin_panel.md), [../08_security/authentication_and_tokens.md](../08_security/authentication_and_tokens.md), [../08_security/remote_access_rule.md](../08_security/remote_access_rule.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/api/middleware/auth.py`, `api/dependencies.py`, `api/routes/*.py`, `security/tokens/auth.py` |

## 2. Method

1. Imported all 29 route modules and walked every `APIRouter.routes[].dependant` for `get_current_user` / `get_current_admin` (259 routes, 3 of them in unmounted modules).
2. Cross-checked the middleware public list and each WebSocket handler's own authentication.
3. Read ownership checks in tasks, chat, schedules, consents, devices (list/register/reconcile), transfers, channels, terminal, agents, account, system user management.
Per-route ownership inside services (transfers, watches, documents, agents, servers) was spot-checked through the `user_id` parameters they receive, not read exhaustively.

## 3. Result summary

Every mounted route is covered by exactly one of: public allow-list (static pages, health, login/register, enroll), the middleware token check only (listed in F3/F4), `get_current_user`, or `get_current_admin`. All admin/observability routes carry the admin dependency; admin dependency re-reads `is_admin` from the DB. All WebSockets authenticate in the handler (login JWT query token or single-use ticket). No route was found that returns another user's data to a logged-in user, apart from F3. The device-scoped token confinement is documented in the device module.

## 4. Findings

| ID | Type | Severity | Finding | Evidence | Suggested fix |
|---|---|---|---|---|---|
| F1 | gap | Medium | Login tokens are validated by signature/expiry only. A deleted user (or one whose password was changed or reset by an admin or after theft) keeps a working token until expiry (default 7 days) on every `get_current_user` route; only admin routes re-read the DB. Effect after deletion on data-bearing routes not exercised (needs verification) | `security/tokens/auth.py:245-290`; `api/dependencies.py:30-41`; `routes/account.py` `change_password`; `routes/system.py:444` | Add a per-user token version (or `password_changed_at`) claim check and a user-exists check (cached) in the middleware |
| F2 | gap | Medium | No throttling or lockout on `POST /auth/login`, `/account/password` current-password check or admin login | grep in `src/pai/api`, `src/pai/security` finds no limiter | Per-IP and per-account backoff |
| F3 | gap | Medium | `POST /plugins/device/{device_id}/reconcile` has no ownership or device-scope check (already ISS-0031) | `routes/plugins.py:282-296` | See ISS-0031 |
| F4 | mismatch | Low | `GET /system/info` and `/system/status` need only any valid login and expose component summaries (device counts, plugin and executor names) of the whole system to every user | `routes/system.py:56-88` | Move behind `get_current_admin` or trim |
| F5 | gap | Medium | Admin delete of a user leaves most data: tasks, schedules, consent grants, notes, watches, agent runs, plugin operations (no FK) and, on SQLite, chat sessions and the others (FKs not enforced: no `PRAGMA foreign_keys`). Consent grants and schedules of a deleted account stay | `storage/models.py` FK list; `storage/database.py:62-69`; `routes/system.py:444-490` | Enable `foreign_keys=ON` for SQLite; delete or anonymise per table in a service |
| F6 | gap | Low | `_require_owned_task` lets any user act on a task whose `user_id` is empty (`if task.user_id and ...`); system tasks have nullable `user_id` (`TaskModel.user_id` nullable) | `routes/tasks.py:75`; `storage/models.py:390` | Treat empty owner as admin-only |
| F7 | debt | Low | Four unmounted router modules, two with no authentication (`audio.py` WS, `builds.py`), one unimportable (`files.py`), one needing an absent package (`metrics.py`); import of `builds.py` creates `data/builds` | `routes/{audio,builds,files,metrics}.py`; not referenced in `server/application.py` | Delete, or mount behind auth with tests |
| F8 | gap | Low | `/auth/refresh`, `/auth/forgot-password`, `/auth/reset-password` are in the middleware public list but implemented nowhere: if added later they are public by default; today they 404 | `api/middleware/auth.py:38-40` | Remove from the list until implemented |
| F9 | gap | Low | WebSocket and SSE auth puts the login JWT in the URL (`?token=`). `pai` runs uvicorn with `access_log=False` and our `LoggingMiddleware` redacts `token`, but `uvicorn pai.server.app:create_app --factory` (the other command in CLAUDE.md) keeps uvicorn's access log, which prints the query string for WebSocket and SSE requests; WebSocket requests never pass `LoggingMiddleware` (HTTP only). Cf. ISS-0053 | `main.py:25`; `middleware/logging.py:84-86`; `routes/{agents,chat,voice,devices}.py` WS handlers | Use one-time tickets (as channels/terminal do) for all WebSockets; or document `--no-access-log` |
| F10 | gap | Low | Open self-registration; first registered user becomes admin (race between count and insert); promotion by `PAI_ADMIN_EMAILS` only needs the e-mail address to be registered (no verification of e-mail ownership: whoever registers an admin-listed address first gets admin) | `routes/auth.py:84-88, 130-140` | Registration switch/invite; verify e-mail for admin promotion |
| F11 | debt | Low | `api.cors.enabled` and `server.shutdown_timeout` config keys are read nowhere; CORS middleware always added | `server/application.py:56-63`; `config/models/app.py:12-31` | Honour or remove |
| F12 | gap | Low | User web pages (settings/chat/login) carry inline scripts, hold the token in `localStorage`/`sessionStorage` and are served without CSP; the admin SPA has CSP but also `localStorage`. Their content was not reviewed for XSS | `api/user/*.html`; `routes/auth.py` `login_panel`; `admin/static/js/api.js:6-29` | Add CSP (nonce) to user pages; consider `HttpOnly` cookie only |
| F13 | gap | Low | Admin PATCH allows removing admin from oneself or the last admin; password reset by admin does not revoke tokens | `routes/system.py:409-441` (`admin_update_user`) | Guard last admin |
| F14 | doc | Low | CLAUDE.md says `request.app.state.ctx`; actual `app.state.context` | `server/lifespan.py:30`, `app_context.py:404` | Fix CLAUDE.md |
| F15 | mismatch | Low | CLAUDE.md lists the embedded device agent (`PAI_EMBED_AGENT`, `PAI_BACKEND_URL`, ...) as optional config; the lifespan code that starts it is commented out | `server/lifespan.py:124-134` | Re-enable or remove from CLAUDE.md |
| F16 | doc | Low | Stale or misleading text: `api.js` header says token kept in "memory + sessionStorage only" but uses `localStorage`; `/system/health` hardcodes version `1.0.0` | `admin/static/js/api.js:1,22`; `routes/system.py:53` | Fix text; use `pai.version` |
| F17 | debt | Low | Login logs the e-mail address in clear (DEBUG every attempt, WARNING on unknown user), contradicting the trace comment "never log the full email" | `routes/auth.py:183,197` | Log the domain or id only |

Known and not repeated: ISS-0021 (403 vs 404 for foreign devices), ISS-0030 (`/plugins/system/reload` fails in-flight installs), ISS-0010 (audit log in memory), ISS-0053.

## 5. CLAUDE.md claims checked for this module

| Claim | Result | Evidence |
|---|---|---|
| Run server with `.venv/bin/pai` or `uvicorn pai.server.app:create_app --factory --reload` | Confirmed | `pyproject.toml:90`, `server/app.py` |
| Access `request.app.state.ctx` (`PAIAppContext`) | **Contradicted** (`state.context`) | `lifespan.py:30`, no `state.ctx` in `src/` |
| New route: `Depends(get_current_user)` and return a Pydantic model | Confirmed as convention; many routes return dicts | e.g. `routes/system.py:72`, `account.py` `my_devices` |
| Main DB PostgreSQL default; SQLite supported; `create_all` + `upgrade_schema`; memory stores stay SQLite | Confirmed (code read; PostgreSQL not run) | `database.py`, `migrations.py` |
| `sqlite_to_postgres` one transaction, sequences reset, counts checked | Confirmed (code); untested end to end | `sqlite_to_postgres.py:54-103` |
| Database admin card `GET /admin/database` uses `Database.health()` | Confirmed | `routes/admin.py` (route present), `database.py:112` |
| `PUT /system/settings`, `POST /system/reload` exist and are admin only | Confirmed | `routes/system.py:202,230` |
| Per-user limit `PUT /system/users/{id}/usage-limit` admin; `GET /account/usage`; `GET /system/users/usage` | Confirmed | `routes/system.py:263,276`; `account.py` `my_usage` |
| Login tokens signed with `SECURITY__JWT_SECRET`, `create_app` calls `configure_jwt_secret` | Confirmed | `server/application.py:39` |
| Token lifetime `PAI_JWT_EXPIRES_MINUTES` default 7 days | Not re-checked here (security module) | `security/tokens/auth.py` |
| Device tokens only on `device_path_allowed`; `get_source_device_id` returns the token's device | Confirmed | `middleware/auth.py:100-111`, `dependencies.py:60-68` |
| `GET /api/v1/account/settings` static shell, alias `/settings` | Confirmed | `application.py:104-110`, middleware public list |
| Embedded device agent via `PAI_EMBED_AGENT` | **Contradicted** (disabled) | `lifespan.py:124-134` |
| Admin console is the one place with `style-src 'unsafe-inline'` (terminal page only) | Confirmed | `admin/static_app.py:19-20` |
| "No test files at the top level of tests/" | Not checked | |

## 6. Tests

No test iterates all routes to assert authentication; suggested as the regression guard for F3/F4/F7. Existing relevant tests: `tests/server/test_public_health.py`, `tests/server/test_account_and_remote_access_api.py`, `tests/security/test_device_enrollment.py`.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial audit record | Design documentation pass |

## Deep audit 2026-12-11

Second pass, dynamic: all results, tables and reproduction in [../08_security/authorization_matrix_results.md](../08_security/authorization_matrix_results.md). Updates to this register:

| Finding | Update |
|---|---|
| F1 (tokens survive deletion/password change) | CONFIRMED by running; wider than written (list routes, `POST /chat`, device register still work for a deleted user; no mandatory `exp`) |
| F2 (no throttling) | CONFIRMED: 25 wrong logins, no 429 |
| F3 (reconcile, ISS-0031) | CONFIRMED and upgraded to High: user A forged and wiped plugin install/enable state on B's device |
| F4 (`/system/info`, `/status` for any login) | CONFIRMED: A gets 200 (anon 401; device token 403) |
| F6 (empty-owner tasks) | not run (needs a system task); code unchanged |
| F9/ISS-0097 | CONFIRMED by reading `main.py:25` |
| F10/ISS-0098 | upgraded: case-variant registration of an admin-listed e-mail returns admin (run), see F-SEC-A8 |
| F11/ISS-0099 | CONFIRMED (grep: no reader of `cors.enabled` or `shutdown_timeout`) |
| F12/ISS-0100 | CONFIRMED: no CSP, `X-Frame-Options` or `X-Content-Type-Options` on `/` and `/account/settings` |
| F13/ISS-0101 | CONFIRMED: `PATCH /system/users/{self}` `{"is_admin": false}` 200 and the account loses admin |
| F16/ISS-0103 | CONFIRMED: `/system/health` and `/system/info` return `"1.0.0"` literally |
| New | 8 more findings (F-SEC-A1 to A12): unauthenticated `devices/ws/translate|permissions`, 500 on unknown task ids, `X-PAI-Device-Id` bypass of the remote switches, immortal device tokens, device credential can read user-wide device lists |

The statement in section 3 "No route was found that returns another user's data to a logged-in user, apart from F3" is confirmed for reads and for B-targeted writes (reconcile is the only cross-user write found).

## Change 2026-12-22 (low-severity batch)

ISS-0094: `_require_owned_task` treats an ownerless task as nobody's (404). ISS-0194: `narrow_to_device_scope` limits `/account/devices`, `/plugins/updates` and `/plugins/operations` to the device credential's own device. Tests: `tests/server/test_task_owner_guard.py`, `tests/security/test_device_enrollment.py`.
