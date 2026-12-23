# API Routes and Middleware

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-002 |
| Title | HTTP/WS route inventory, authentication middleware, dependencies |
| Module | [09 API and server](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Partly Verified (`tests/server`, `tests/admin`: 297 passed, 1 env failure) |
| Owner | API / server |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.1 |
| Related Documents | [authorization_review.md](authorization_review.md), [app_factory_and_lifespan.md](app_factory_and_lifespan.md), [../03_device_management/device_enrollment_and_credentials.md](../03_device_management/device_enrollment_and_credentials.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/api/routes/*.py`, `src/pai/api/dependencies.py`, `src/pai/api/middleware/{auth,logging}.py`, `src/pai/server/application.py` |

## 2. Problem Statement

Every route must be reachable only by the principal that may use it. The inventory below records, per router file, how that is enforced.

## 3. Current Implementation

### 3.1 Two layers of authentication

1. `AuthMiddleware` (HTTP only). Public (no token): `/`, `/health`, `/docs`, `/redoc`, `/openapi.json`, `/favicon.ico`, `/chat` (web shell), `/web-device.js`, `/site.css`, `/settings`, and under `/api/v1`: `/health`, `/system/health`, `/devices/enroll`, `/auth/register`, `/auth/login`, `/auth/refresh`, `/auth/forgot-password`, `/auth/reset-password`, `/account/settings`, `/account/help`, `/system/admin`, `/system/admin/legacy`; prefixes `/admin/static/`, `/theme/`. `OPTIONS` passes. Token sources: `Authorization: Bearer`, then cookie `access_token`, then (GET `/tasks/{id}/events` only) `?token=`. Login JWT -> `request.state.user_id`; else a device-scoped JWT is accepted only if `device_path_allowed` -> sets `state.device_scope`. Else 401 `missing_token`/`invalid_token`, or 403 `device_scope`.
   `/auth/refresh`, `/auth/forgot-password`, `/auth/reset-password` are on the public list but **no such routes exist** (`grep` finds them only in the middleware): 404 today, a trap if one is added without thought (F8).
2. Route dependencies: `get_current_user` (401 if `state.user_id` missing; does not consult the DB), `get_current_admin` (DB lookup of `users.is_admin` on every call, so demotion is immediate). WebSockets are not covered by the middleware and authenticate in the handler: `?token=<login JWT>` (agents, chat, tasks, voice, device WS; device WS also accepts a device token for its own device), single-use `?ticket=` (channels, terminal).

### 3.2 Route inventory (generated 2026-12-11 by importing every router and reading `dependant` dependencies; "U" = `get_current_user`, "A" = `get_current_admin`, "MW" = middleware token only)

| File (prefix under `/api/v1`) | Routes | Auth | Ownership / notes |
|---|---|---|---|
| `auth.py` (`/auth`) | 4 | register/login/GET login page public; `/me` U | See user accounts doc |
| `account.py` (`/account`) | 12 | U; `settings` and `help` pages public (static) | Everything keyed by caller id |
| `chat.py` (`/chat`) | 9 (1 WS) | U; WS token | Sessions/messages by `(session_id, user_id)` in `ChatRepository`, 404 otherwise |
| `tasks.py` (`/tasks`) | 12 (1 WS) | U | `_require_owned_task`: 404 unknown, 403 other user; a task whose `user_id` is empty is open to any user (F6) |
| `task_stream.py` | helper, no routes | n/a | SSE/WS stream logic, `check_stream_access` |
| `consents.py` (`/consents`, `/authorize/preflight`) | 4 | U | grants listed/revoked per user |
| `devices.py` (`/devices`) | 23 (3 WS) | U; public: `enroll`, `token/refresh` (device token), WS | 403 vs 404 mix: ISS-0021. `GET /devices/list/{user_id}` refuses a foreign id (403) |
| `push_tokens.py` (`/devices/{id}/push-token`) | 2 | U | |
| `channels.py` (`/channels`, `/devices/{id}/channels`) | 7 (1 WS) | U; WS ticket | owner re-checked in `attach` |
| `terminal.py` (`/terminal`) | 5 (1 WS) | U; WS ticket | owner of device + password, see CLAUDE.md |
| `plugins.py` (`/plugins`) | 25 | 18 U, 1 A (`POST /plugins/system/reload`), 6 MW only: `GET /plugins/{id}`, `/{id}/manifest.json`, `/artifacts/{path}`, `/system/status`, `/versions-info`, `POST /device/{id}/reconcile` | reconcile has no owner check: ISS-0031 |
| `transfers.py` (`/transfers`) | 10 | U | service takes `user_id` + device |
| `watches.py` (`/watches`) | 6 | U | |
| `schedules.py` (`/schedules`) | 8 | U | `_owned` helper |
| `agents.py` (`/agents`) | 12 (1 WS) | U; WS token | `agents.log(user_id, agent_id)` |
| `notes.py` (`/notes`) | 5 | U + `require_notes_enabled` | |
| `documents.py` (`/documents`) | 14 | U | uploads by owner |
| `servers.py` (`/servers`) | 12 | 8 U, 4 A (`/servers/admin/*`) | one server per user (`/servers/me`) |
| `voice.py` (`/voice`) | 2 (1 WS) | `capabilities` U; WS token | |
| `updates.py` (`/updates`) | 5 | `manifest` U (device-token allowed); `status|check|install|rollback` A | |
| `system.py` (`/system`) | 35 | 30 A; public `health`, `admin`, `admin/legacy`; MW only `info`, `status` (F4) | users, devices, tasks, settings, reload, LLM usage/credits |
| `observability.py` (`/system/traces`) | 9 | A (router-level) | |
| `admin_ai.py` (`/system/ai`) | 1 | A | SSE |
| `admin.py` (`/admin`, only if `admin.enabled`) | 27 | A (router-level `dependencies=[Depends(get_current_admin)]`) | `AdminService`, 503 if disabled |
| `home.py` (no prefix) | 5 | public static: `/`, `/chat`, `/web-device.js`, `/site.css`, `/theme/{asset}` (whitelisted 8 files) | |

Totals: 259 routes found, 256 mounted. Also `GET /settings` redirects to `/api/v1/account/settings` (defined in `application.py`).

### 3.3 Unmounted router modules (dead code)

`audio.py` (`WS /ws/stt`, **no authentication**, loads `faster_whisper` at import), `builds.py` (`GET /api/v1/builds[/download/{filename}]`, **no authentication**, creates `./data/builds` at import, hard-codes the prefix), `files.py` (imports `pai.config.config` and `pai.kernel.ai_kernel`, which do not exist: the module cannot be imported), `metrics.py` + `middleware/metrics.py` (need `prometheus_client`, which is not installed). None is included in `create_app`; nothing imports them (`grep`). If `audio` were mounted its WebSocket would be unauthenticated (the middleware does not run for WebSockets and the handler checks nothing); `builds` would only be protected by the middleware's generic token check, with no per-user logic. Remove them or document intent (F7).

### 3.4 Error shapes

Auth middleware: `{"detail", "code"}`. Routes mostly `HTTPException(status, detail)`. The global `RequestValidationError` handler (`schedules.request_validation_handler`) reshapes the 422 body only when `"/schedules"` is in the path and delegates to FastAPI's default handler otherwise (`routes/schedules.py:66-75`; substring match, so any path containing `/schedules` is reshaped).

## 4. Status with evidence

- Inventory is generated from code, not documentation. Script kept in the audit scratchpad, reproducible by importing `pai.api.routes.*` and walking `APIRouter.routes[].dependant`.
- Public-path behaviour tested: `tests/server/test_public_health.py`, `tests/server/test_account_and_remote_access_api.py::test_the_settings_page_is_served_without_data_and_the_api_needs_a_login`. No dedicated test of `AuthMiddleware` (token sources, cookie path, device-scope refusal except via `tests/security/test_device_enrollment.py`) or of the "every route has auth" invariant: a parametrised test over `app.routes` asserting each non-public route has either a middleware-covered path or an auth dependency would catch regressions (suggested).

## 5. Known Limitations

- Cookie auth is accepted for every method; it is set `secure=True`, `SameSite=lax`, `max_age` 1 h (token lifetime is 7 days). There is no CSRF token; SameSite=Lax is the only protection for cookie-bearing POSTs.
- Mixed 403/404 for foreign resources (ISS-0021; tasks and schedules return 403 for another user's object, chat sessions 404).
- Routers repeat `device ownership` logic instead of one dependency.
- Security headers (ISS-0441, `pai/api/security_headers.py`): `SecurityHeadersMiddleware` (outermost, pure ASGI) adds
  `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, a minimal `Permissions-Policy` (microphone on
  this origin only) and `frame-ancestors 'none'; base-uri 'none'; object-src 'none'` to every response that does not
  set its own; `Strict-Transport-Security` (`api.hsts_max_age_seconds`, default one year, 0 = off) only over https,
  where `X-Forwarded-Proto` counts only from `api.trusted_proxies`. The user web pages (`/`, `/chat`, `/reset-password`,
  the sign-in page, help, settings, the old admin page) are served by `user_page_response`: `script-src 'self'` plus the
  sha256 of each inline `<script>` of the page as sent, so an injected script does not run. Styles keep
  `'unsafe-inline'` (the pages use `style=` attributes; a style cannot run code). The web voice's microphone worklet
  is a file (`/mic-worklet.js`), not a `blob:` script. A page must not use inline `on*=` handlers or `javascript:`
  links (the CSP blocks them; `tests/server/test_security_headers.py` checks every page).
- `GET /system/health` answers `{status, system}` to anonymous callers; the exact `version` only with a valid login
  token (the app's update check sends one) (ISS-0441).

## 6. Tests

`tests/server/*` (57 test functions; `test_security_headers.py` for ISS-0441), `tests/admin/test_admin_api.py`, `tests/admin/test_admin_server_http.py`, `tests/security/test_device_enrollment.py`.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial audit document | Design documentation pass |
| 2026-12-23 | 1.1 | Security headers on every response, script-hash CSP on the user web pages, version hidden from the public health answer | ISS-0441 |

## Deep audit 2026-12-11

Deep audit: the route inventory above was executed (240 method+path rows, all caller types) in [../08_security/authorization_matrix_results.md](../08_security/authorization_matrix_results.md).
Corrections: (1) `AuthMiddleware` does not run for WebSockets, so every WS handler must authenticate itself; `devices/ws/permissions` and `devices/ws/translate`
(`routes/devices.py:888-910`) never do and accept anonymous clients (run). (2) `GET /tasks/{id}` and the control routes answer 500 for an unknown id (`TaskNotFoundError` is not caught),
403 for a foreign one: see section 5.2 of the matrix document for the whole 403/404 table. (3) Device credentials may read user-wide lists (`GET /account/devices`, `/plugins/catalog`, `/plugins/updates`, `/plugins/operations`).

## Change 2026-12-22 (low-severity batch)

ISS-0095: the never-mounted routers `audio`, `builds`, `files`, `metrics` were deleted. ISS-0096: `/auth/refresh` and `/auth/forgot-password` removed from the middleware public list.
