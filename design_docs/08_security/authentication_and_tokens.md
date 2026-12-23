# Authentication and Tokens

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-002 |
| Title | Authentication, login JWT, device-scoped JWT, task tokens |
| Module | [08 Security](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [authorization_pipeline.md](authorization_pipeline.md), [../03_device_management/README.md](../03_device_management/README.md) (enrollment flow, device registration), [../09_api_and_server/README.md](../09_api_and_server/README.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/security/tokens/auth.py`, `tokens/device_scope.py`, `tokens/issuer.py`, `tokens/validator.py`, `src/pai/api/middleware/auth.py`, `src/pai/server/application.py:39`, `src/pai/config/app.py:130-140` |

## 2. Problem Statement

Three different bearers exist: a person logged in, a managed container that must act only as one device, and a short proof that one
task was authorized. They must not be interchangeable.

## 3. Goals and Non-Goals

### Goals
- No forgeable login (no default or weak signing secret).
- A device credential cannot do anything a login can, except a fixed list of device routes for its own device.
- Task tokens bind to plugin, capability, device and task.

### Non-Goals
- Refresh tokens or sliding sessions (`auth/refresh` is a public path, see below; token lifetime is a fixed 7 days).
- Encryption at rest: `SECURITY__ENCRYPTION_KEY` is required but nothing uses it (`config/app.py` comment).

## 4. Current Implementation

### Login token (`tokens/auth.py`)
- Passwords: bcrypt, 12 rounds, input truncated to 72 bytes (`auth.py:50`, `102-104`, `127`); `verify_password` never raises and refuses a non-bcrypt
  stored hash with a warning (172-182). Async wrappers run bcrypt in a thread (201-208).
- JWT: HS256, claims `sub`, `iat`, `exp` (`create_access_token`, 215-242); lifetime `PAI_JWT_EXPIRES_MINUTES`, default 10080 (7 days) (43-45).
- Secret rules (`validate_jwt_secret`, 70-82): empty or blank, any value in `_PLACEHOLDER_SECRETS` (case-insensitive, 62-65), or under 32
  characters raise `ValueError`. `create_app` calls `configure_jwt_secret(config.secrets.jwt_secret)` first, so the server does not start
  with a bad secret (`server/application.py:39`). Outside a server the env var `SECURITY__JWT_SECRET` is read on first use (91-95).
  The config field `jwt_secret` has no default (`config/app.py:134-137`).
- `decode_access_token` returns `None` on missing, expired, invalid, wrong-key, `typ=device` or no `sub` (245-287). It never raises.
- `security.authentication.access_token_expire_minutes` (30) is not used for signing, as CLAUDE.md says.

### Device token (`tokens/device_scope.py`)
- `create_device_token`: HS256, `sub`, `dev`, `typ=device`, 7 days (33-39); same secret as login. `decode_device_token` requires `typ=device` (51).
- Enrollment secrets: `pai_enr_` + 32 random bytes, only the SHA-256 is stored (58-64); lifetime constant 15 minutes (29). Minting and
  `POST /devices/enroll` are module 03.
- `device_path_allowed(method, path, device_id)` is a regex allow-list (74-100): register, token refresh, own heartbeat / crash-report /
  remote-access, plugin catalog reads and install reports, own plugin config and permissions, transfers. `{dev}` is substituted with the
  token's own device id, so another device's path does not match.
- `enforce_device_scope` returns 403 when a route body names a device other than the token's (103-107).

### `AuthMiddleware` (`api/middleware/auth.py`)
- Public: a fixed set of exact paths (18-40, including `/auth/login`, `/auth/register`, `/auth/refresh`, `/devices/enroll`) and the prefixes
  `/admin/static/`, `/theme/` (50).
- Token from `Authorization: Bearer`, else the `access_token` cookie; `GET /tasks/{session}/events` (SSE) also takes a single-use `?ticket=` and never `?token=` any more (ISS-0442, see section 10).
- Order: `decode_access_token`; if `None`, `decode_device_token`; a device token on a path not in the allow-list gets 403 `device_scope`
  (98-109). State carries `user_id` and `device_scope` (135).

### Failed-login throttle (`security/login_throttle.py`)
- `POST /auth/login` keeps two in-memory sliding windows (5 minutes): failures per (client address, e-mail), limit 10, and per client
  address, limit 40. Over the limit the answer is 429 with `Retry-After`, before the password is checked. A success clears the pair;
  unknown accounts count like wrong passwords. The counter lives on `app.state` (one per app), is bounded to 20 000 keys and is lost on
  restart.
- **Real client address (ISS-0436, 2026-12-23).** The address is `pai.api.client_address.client_address(request)`: the direct peer,
  unless that peer is in `api.trusted_proxies` (IPs / CIDR ranges, default empty); then `CF-Connecting-IP`, else the first
  `X-Forwarded-For` hop, when it is a valid IP. Before this every caller behind the cloudflared tunnel shared the tunnel's address, so 40
  failures in 5 minutes from anyone locked EVERY user out and the guessing budget was one global one. A header from an untrusted peer is
  ignored (a direct caller cannot pick a fresh address per try).
- **Per-account limit (ISS-0436).** A third window counts failures per e-mail from any address: 30 per hour, then 429 for that account,
  so an attacker rotating addresses has a bounded budget per account. An address that signed in to that account successfully in the
  last 30 days is exempt from this limit (still subject to the other two), so an attacker cannot lock the owner out from where the owner
  usually signs in; the lock ends with the window. A success clears the account counter.
- Not covered: password change and registration are not throttled. ISS-0091, ISS-0193, ISS-0436.

### Task tokens (`tokens/issuer.py`, `validator.py`)
HMAC-SHA256 over canonical JSON, key `os.urandom(32)` per process, 300 s TTL, compared with `hmac.compare_digest`. Tokens are never persisted,
so a server restart invalidates all outstanding tokens; `TaskManager` re-authorizes just before dispatch. `models.py` (`SecurityToken`) is unused.

### Limitations and known issues
- `decode_device_token` and `decode_access_token` do not require the `exp` claim (`jwt.decode` default); only a holder of the secret could mint one without it.
- A login token signed with a short secret raises a warning in tests only (`InsecureKeyLengthWarning` seen in `test_jwt_secret.py`); the server path refuses short secrets.
- `/auth/refresh` is public; whether it requires a valid token is in the API module and was not audited here.
- Rotating `SECURITY__JWT_SECRET` signs out every user and device at once (same key for both bearer types).

## 5. Proposed Design

None.

### Security and reliability
Fail closed: every decode path returns `None` on error. Logs record the first 8 characters of ids, never tokens (`auth.py` middleware lines 103, 130).

## 6. Design Alternatives

A separate signing key for device tokens would let an operator revoke devices without logging users out; not implemented.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Secret validation at startup | Done | `auth.py:70-95` |
| 2 | Device-scoped credential and allow-list | Done | `device_scope.py` |
| 3 | Separate key or revocation list for device tokens | Not started | none |

## 8. Implementation Status

Implemented, Verified. `tests/security/test_jwt_secret.py` (9 tests: unusable secrets refused, no default, env var, legacy variable ignored,
round trip, old public default cannot forge a login, rekey, whitespace), `tests/security/test_device_enrollment.py` (8 tests), 153 passed in
the combined run on 2026-12-11.

## 9. Testing and Validation

Acceptance: a token minted with another secret, with `typ=device`, or expired decodes to `None`; a device token on `/chat` or another device's
path is refused. Stream tickets and header auth on sockets: `tests/security/test_stream_tickets.py`, `tests/task_events/test_task_sse.py` (ISS-0442).

## 10. Known Limitations and Future Work

See section 4. Also: **device tokens are now revoked on device deletion (ISS-0262, 2026-12-13)**: `DeviceManager.unregister` writes a tombstone
(`device_revocations`: `device_id`, `revoked_at`, kept 8 days, longer than the 7-day token) and `DeviceTokenGuard`
(`security/tokens/device_revocation.py`) refuses a device token whose `iat` is at or before it, or whose device row is gone or belongs to another
user. `AuthMiddleware` and the device WebSocket both ask it (revoked = 401 `device_revoked`; lookup failure = 503, fail closed), including
`/devices/token/refresh`. `POST /devices/register` alone tolerates a not-yet-registered device (the enrollment bootstrap). A positive answer is
cached 30 s; deletion forgets it at once. **Login tokens now die with the account's credentials (F-SEC-A7, ISS-0272, 2026-12-13).** `users.tokens_valid_after` (epoch seconds) is set by a password change (`POST /account/password`) and an admin reset (`PATCH /system/users/{id}` with a password); `LoginTokenGuard` (`security/tokens/login_revocation.py`) refuses a login token whose `iat` is before it, or whose user row no longer exists (admin delete). `AuthMiddleware` (401 `login_revoked`) and every WebSocket that takes `?token=` ask it: chat, agents, task stream and voice through the one helper `authenticate_login_token` (signature, expiry and revocation; ISS-0434, the voice and task-stream sockets used to decode only, so a stolen token outlived a password change there; a test fails if a WebSocket route decodes a token on its own), the device socket (device or login token) itself; a lookup failure fails closed (middleware 401, WebSocket closed). A positive answer is cached 30 s; a change or deletion forgets it at once on this process. `decode_access_token` now also requires an `exp` claim. The password change hands back a fresh `access_token` so the caller keeps its own session (the web Settings page stores it); every other session must sign in again. Limits: an old token minted in the very second of the change survives (whole-second `iat`); with several server processes another process may honour the old token for up to 30 s (the cache); login cookies are not cleared. Still open: a separate signing key for device tokens, and re-checking a permission during a long run (ISS-0015 remainder).

**Sign out and cookie origin (ISS-0443, 2026-12-23).**
- Login tokens carry a random `jti`. `POST /auth/logout` ends the token of that request: its `jti` goes into
  `revoked_login_tokens` (pruned once past its expiry) and the guard refuses it at once in this process; another process
  notices within the 30 s cache (`LoginTokenGuard.jti_is_current`). The cookie is cleared. A token issued before tokens had
  a `jti` answers `revoked: false` and lives until it expires. `POST /auth/logout-all` ("sign out everywhere") sets
  `tokens_valid_after` like a password change and also ends the calling token by its id; audited `sessions_ended`. The
  admin panel, the legacy admin page, the web chat and settings pages and the app call `/auth/logout` when the user signs out
  (best effort; a 401 that already ended the session does not).
- The `access_token` cookie is `SameSite=Strict`, and a request that authenticated with the COOKIE and is not
  GET/HEAD/OPTIONS must carry an `Origin` (else `Referer`) naming this server (`Host` or `integrations.public_base_url`),
  or it gets 403 `cross_site_request` (`pai/api/csrf.py`, `AuthMiddleware`). Sibling sub-domains are the same "site" for
  SameSite, so the cookie alone was not enough. Bearer-header requests are unaffected.

**Tokens out of URLs (ISS-0442, 2026-12-23).** The 7-day login token used to travel as `?token=` on every WebSocket and on the SSE task stream, where proxies, Cloudflare and uvicorn's logs keep it (uvicorn logs WebSocket request lines on `uvicorn.error`, which the ISS-0097 filter did not cover). Now `pai.security.tokens.stream_ticket.authenticate_stream` is the one way a login socket (chat, agents, tasks, voice) authenticates: an `Authorization: Bearer` header first (native clients, the device agent), else a single-use `?ticket=` from `POST /auth/stream-ticket` (called with the header or cookie; 60 s, stored only as a hash in a `TicketStore`, bound to the user and to the issuing token's `iat`, so a password change or deletion in between refuses it; a device credential cannot ask for one), else the DEPRECATED `?token=` while `security.authentication.allow_token_in_url` is on (default on, for apps and device agents installed before this change). The device socket takes the same three (header for device credentials too). The SSE task stream takes the header, the cookie or a ticket, never `?token=`. Clients: the app asks a ticket per connection attempt (`ApiClient.streamAuthQuery`, falls back to `?token=` from a server without the route), the web chat's voice socket uses a ticket, the device agent and `pai-device voice` send the header. Logs: `RedactTokenFilter` is on `uvicorn.access`, `uvicorn.error` and the `websockets` loggers, and the loguru bridge redacts `token=` / `ticket=` / `access_token=` in every forwarded message. Remaining: turn `allow_token_in_url` off once every installed app and agent is updated; tickets live in one process's memory (several server processes would need a shared store, like the terminal's).

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-13 | 1.1 | Device-token revocation on device deletion | ISS-0262 |
| 2026-12-13 | 1.2 | Login tokens revoked by password change and account deletion; `exp` required (F-SEC-A7) | ISS-0272 |
| 2026-12-14 | 1.3 | Failed-login throttle on `/auth/login` | ISS-0091, ISS-0193 |
| 2026-12-23 | 1.4 | Every `?token=` WebSocket (chat, agents, tasks, voice) authenticates through `authenticate_login_token` (revocation included); voice keeps only an owned source device | ISS-0434 |
| 2026-12-23 | 1.5 | Throttle keyed on the real client behind a trusted proxy (`api.trusted_proxies`); per-account failure limit with known-address exemption | ISS-0436 |
| 2026-12-23 | 1.6 | Sign out (`/auth/logout` per token by `jti`, `/auth/logout-all`); cookie `SameSite=Strict` and origin check on cookie-signed writes | ISS-0443 |
| 2026-12-23 | 1.7 | Login token out of stream URLs: header or single-use `?ticket=` (`POST /auth/stream-ticket`), deprecated `?token=` behind `allow_token_in_url`; `uvicorn.error` and the loguru bridge redact URL secrets | ISS-0442 |

## 12. References

`CLAUDE.md` "Security Notes" (login tokens, device credentials); `docs/api_reference/test.md`.

## Deep audit 2026-12-11

Dynamic results in [authorization_matrix_results.md](authorization_matrix_results.md) (5.4) and [security_code_sweep.md](security_code_sweep.md) (7):

- Confirmed safe: `alg: none`, `HS512`, wrong key, expired, `typ=device` on login routes, `kid` junk (ignored). The signing secret has no fallback.
- **ISS-0015 CONFIRMED and stronger than recorded.** Deleting the device stops `heartbeat` and the catalog (404) but `POST /devices/token/refresh` still returns a new 7-day token, also after the owning account was deleted: the refresh only copies the token's own claims (`routes/devices.py` `refresh_device_token`). A leaked device token is therefore renewable forever. Same signing key as login tokens (separation is by the `typ` claim only).
- **Login tokens** (first pass F1 "needs verification", now CONFIRMED): not revoked by password change; after the account is deleted the old token still answers 200 on `GET /tasks`, `/chat/sessions`, `/schedules`, `/plugins`, `/documents/uploads`, `POST /chat`, `POST /devices/register` (only `/auth/me`, `/account/profile`, `/notes` notice). A token without `exp` is accepted.
- **ISS-0102 CONFIRMED** (`routes/auth.py:183,197` log the e-mail in clear).
- No lockout or rate limit on login (25 wrong passwords in a row, then success).
