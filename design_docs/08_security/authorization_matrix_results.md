# Authorization Matrix Results (dynamic audit)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-010 |
| Title | Dynamic authorization matrix over the HTTP and WebSocket surface, token handling and the capability pipeline |
| Module | [08 Security](README.md) |
| Status | Audit record (evidence, not a design) |
| Implementation status | Verified: every result below was produced by running the real app in-process on 2026-12-11 (commands in section 9) |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [authorization_pipeline.md](authorization_pipeline.md), [consent_and_approval_binding.md](consent_and_approval_binding.md), [remote_access_rule.md](remote_access_rule.md), [authentication_and_tokens.md](authentication_and_tokens.md), [taint_and_untrusted_data.md](taint_and_untrusted_data.md), [security_code_sweep.md](security_code_sweep.md), [../09_api_and_server/authorization_review.md](../09_api_and_server/authorization_review.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/api/middleware/auth.py`, `src/pai/api/dependencies.py`, `src/pai/api/routes/*.py`, `src/pai/security/manager.py`, `src/pai/security/consent/*`, `src/pai/tasks/manager.py` |

## 2. Problem Statement

[authorization_review.md](../09_api_and_server/authorization_review.md) (first pass) read the code. This document records what the running
app actually answers, route by route, for the caller types that matter, and what the capability pipeline does with adversarial inputs.

## 3. Goals and Non-Goals

Goals: one matrix over every mounted route; every WebSocket; token edge cases; adversarial cases through the real `SecurityManager`/`TaskManager`.
Non-goals: load testing, PostgreSQL, a real device socket, a real LLM, the unmounted modules (`audio.py` WS, `builds.py`, `files.py`, `metrics.py`).

## 4. Method

`create_application(isolated_config(tmp))` (temp SQLite, fake voice) under `TestClient`, three accounts (first registrant is admin, plus users
Alice "A" and Bob "B"), one device each. For B: a note, an uploaded document, a schedule, a chat session, a task (created through
`TaskManager.create_task`) and a watch (`WatchService.create`). Every `Route` under `/api/v1` (240 method+path rows) was called as:

| Caller | Meaning |
|---|---|
| anon | no `Authorization` header |
| A on B | A's login token, path ids replaced by B's real ids (empty JSON body for writes) |
| A on nx | A's token, path ids replaced by a nonexistent id (to compare with "A on B": any difference is an existence oracle) |
| A on admin | A's token on the 76 routes that depend on `get_current_admin` |
| devA | a device-scoped token of A's device, on every route (own device ids, then B's device ids) |

A second pass sent valid bodies for the routes that returned 422 in the first (36 routes: device switches, push token, invoke, preflight, install,
report-install, reconcile, plugin config, transfers, channels, terminal, schedules, chat, agents, documents).

## 5. Results

### 5.1 HTTP matrix (Verified)

| Check | Result |
|---|---|
| anon on 240 rows | 231 x 401, 6 x 200 and 3 x 422 (login page, settings/help shells, admin SPA shells, `/system/health`, `POST /auth/login|register`, `POST /devices/enroll`): exactly the documented public list |
| A on the 76 admin routes | 76 x 403 |
| A on B's ids (122 id-bearing rows, plus the second pass) | no route returned B's data or changed B's state, with ONE exception (F-SEC-A1 below) |
| devA on all routes | 203 x 403 (`device_scope`), 18 x 200, 9 x 404, 9 x 422, 1 x 201: the 200/201 rows are exactly `device_path_allowed` (own heartbeat, crash-report, catalog, plugin reports, enrollment refresh, own transfers) plus public pages |
| devA on B's device ids | 403 or 404 everywhere except the user-wide reads `GET /account/devices`, `/plugins/catalog`, `/plugins/updates`, `/plugins/operations` (F-SEC-A6) |
| 5xx | `GET/POST /tasks/{unknown id}` x6 return 500 (F-SEC-A3); `/servers/*` 503 `managed_servers_disabled`; `GET /updates/manifest` 502 `bad_manifest` (no manifest in the temp state); error bodies were `Internal Server Error` or a short code, never a traceback or a path |

### 5.2 Existence leaks (403 vs 404), Verified

| Route (A acting on B's id vs unknown id) | B's id | unknown id |
|---|---|---|
| `GET /tasks/{id}`, `POST /tasks/{id}/cancel,pause,resume,retry,deny` | 403 "Task belongs to another user" | **500** (`TaskNotFoundError` not caught) |
| `POST /tasks/{id}/confirm` | 403 "Not your task" | 404 |
| `GET /tasks/{session_id}/events` | 403 "Session belongs to another user" | 200 empty |
| `POST /devices/{id}/disconnect`, `DELETE /devices/{id}`, `POST /devices/{id}/push-token` | 403 "Not your device" | 404 |
| `POST /devices/{id}/invoke` | 403 "Device belongs to a different user" | 404 |
| `PATCH/DELETE /schedules/{id}`, `POST/DELETE /schedules/{id}/consent` | 403 "Not your schedule" | 404 |
| `POST /chat` with `session_id` of B | 403 "Session not owned by user" | creates the session |
| `GET /chat/sessions/{id}` vs `GET /tasks/{id}/events` for the same id | 404 | 403 (the two routes disagree about one session) |
| WS `chat/{sid}/stream`, `tasks/{sid}/stream` | message "Session belongs to another user" | accepted, no error |

Everything else (notes, documents, watches, agents, channels, transfers, terminal, consents, plugin ops, `/devices/{id}/*` switches, charts of
`/plugins/device/*`) answers 404 for both. Ids are UUIDs / 64-bit random hex, so the oracle needs a guessed id; severity Low, but the
`_require_owned_task` docstring says the 403 is deliberate ("cannot distinguish"), while the 500 for unknown ids defeats it.

### 5.3 WebSockets (Verified unless noted)

| Endpoint | anon | login token, other user's resource | device token | Notes |
|---|---|---|---|---|
| `devices/{id}/ws` | accepted, then error frame `missing_token`, close 4401 | error `device_not_owned` | own device accepted; other device `invalid_token` | auto-register of an unknown id fails with `device_register_failed` (docstring says it registers) |
| `voice/stream` | 4401 | n/a | 4401 | login token accepted; `start_timeout` without `session.start` |
| `chat/{sid}/stream`, `tasks/{sid}/stream` | 4401 | error frame "belongs to another user" | 4401 | |
| `agents/{id}/ws` | 4401 | 4404 for unknown id (other user's agent not created, read: `_owned` in `agents.py`) | 4401 | |
| `channels/{id}/stream`, `terminal/{id}/stream` | 4401 | login token or `?token=` as ticket: 4401 | n/a | tickets only (single use) |
| **`devices/ws/permissions`** | **accepted, no token** | n/a | n/a | logs every frame at INFO, no size cap |
| **`devices/ws/translate`** | **accepted, no token** | n/a | n/a | `audio_buffer += base64.b64decode(...)` with no cap: three 1 MB frames kept the socket open |

`AuthMiddleware` is an HTTP middleware; WebSocket handlers must authenticate themselves, and these two legacy handlers never do.

### 5.4 Login and token handling (Verified)

| Case | Result |
|---|---|
| `alg: none` (PyJWT-encoded and hand-built) | 401 |
| signed with another secret / `HS512` header | 401 (`algorithms=["HS256"]` pinned, `security/tokens/auth.py:261`) |
| expired | 401 |
| `kid` header with a path | 200 (header ignored; no key lookup exists, so no kid attack surface) |
| valid signature, **no `exp` claim** | **200**: never expires (PyJWT does not require `exp`) |
| `sub` of an unknown user | `/auth/me` 404 (fine) |
| device token (`typ=device`) on a login route | 403 `device_scope` |
| password change, then the OLD token | **200** (not revoked) |
| admin deletes B, then B's old token | `/auth/me` 404, `/account/profile` 404, `/notes` 403, but `GET /tasks`, `/chat/sessions`, `/schedules`, `/plugins`, `/documents/uploads` 200, `POST /chat` 200 and `POST /devices/register` 200 (re-creates rows for the deleted user id) |
| login of the deleted user | 401 |
| device token after its device was deleted | `heartbeat` 404 and catalog 404 BUT `POST /devices/token/refresh` **200 with a fresh 7-day token**, also after the owner account was deleted |
| 25 wrong passwords in a row | 25 x 401 in 6.9 s, then the right password 200: no lockout, no 429 |
| login error text | identical for unknown user and wrong password |
| register `Boss@Example.com` when `boss@example.com` exists | **200**: uniqueness is case-sensitive |

### 5.5 Capability pipeline, adversarial cases (Verified; real `SecurityManager`, grant repository on SQLite, `TaskManager`, fake device)

Harness: the `tests/consent` kit (`kit`, `sec`) run as a plugin from the scratch folder (see section 9). `shell.exec` is HIGH, `act.*` fakes are manifest capabilities with `requireConfirmation`.

| Case | Outcome |
|---|---|
| `shell.exec` from voice, agent-autonomous, scheduled, plugin and user-direct origin | all five: task PAUSED waiting for on-screen approval |
| `act.low|med|high` and `camera.snap` from voice and scheduled origin | PAUSED (they carry `requireConfirmation`); `act.free` (no confirmation, no permission) COMPLETED: origin changes nothing for a capability that never asks |
| approve `shell.exec ls` once, repeat the same call | asks again |
| session grant for `pwd`, then `pwd; id`, `pwd `, `PWD` | each PAUSED (exact match on the command) |
| same grant with an extra `cwd` parameter | COMPLETED: keys binding pins only `command` (by design; `cwd` can vary) |
| same grant in another session, for another user | PAUSED both |
| shell grant with `mode=any` / `keys=[timeoutSec]` / `keys=[command,nonexistent]` / `always` | refused: `binding_too_broad`, `binding_too_broad`, `binding_invalid`, `scope_not_allowed` |
| camera control `session` grant | refused `scope_not_allowed` |
| `grant_from_confirmation` called twice for one task (service layer) | second call stores a second grant request (replaces the first: 1 grant); the route guards the replay with a 409 state check, the service does not |
| medium-risk `always` + `any` grant, then other params in another session | COMPLETED (an `always`/`any` grant is session independent, as designed) |
| tainted task with a remembered `always` grant (DAG-scheduler taint metadata) | PAUSED, scopes `[once]` |
| tainted task with `pre_approved=True`, **in-memory `TaskStore`** | COMPLETED without a prompt (ISS-0016 reproduced) |
| same, production `TaskRepository` (SQL): `act.low`, `act.med`, `shell.exec` | PAUSED for all three (ISS-0016 does not reach production) |
| `authorize(approved=True)` for a `system.execute` capability | DENY "Critical-risk operation blocked" (RiskPolicy), not `SystemRestrictionsPolicy` |
| `authorize(approved=True)` for a manifest `risk: critical` capability with NO permission | ALLOW "No permissions required": RiskPolicy only runs when a permission resource exists |
| remote-access switch with a login token | `X-PAI-Device-Id: <target>` turns a 403 `remote_install_disabled` into the local path (409 offline) (F-SEC-A2) |

`input_grant_scope: session` and the voice/ScheduleValidator rules were not re-run beyond the existing tests: `tests/consent tests/security tests/planning/test_task_taint.py`: 166 passed, 2 skipped (the two skips need session grants), 2026-12-11.

## 6. Findings

| ID | Type | Severity | Finding | Evidence | Suggested fix |
|---|---|---|---|---|---|
| F-SEC-A1 | vuln | High | `POST /plugins/device/{device_id}/reconcile` has no ownership check (ISS-0031). User A reported `camera_linux` 1.0.5 enabled on B's device (B then lists it as installed and enabled) and later wiped it with an empty list | `routes/plugins.py:282-296` (no `get_current_user`); run: A `reconcile` on B -> `added:["camera_linux"]`, B `installed` shows `enabled_on_device: true`; empty list -> `removed:["camera_linux"]` | Require the owner (or the device's own credential) and apply `enforce_device_scope` |
| F-SEC-A2 | vuln | High | The per-device remote-access switches are advisory against any holder of a login token: "from the device itself" is the client-supplied `X-PAI-Device-Id` header (or the `device_id` in a chat body) | run: install with no header 403, with `X-PAI-Device-Id: <target>` 409 (passes the switch); `dependencies.py:67-77`; `routes/chat.py` `ChatRequest.device_id` accepted for another user's device id too (200) | Bind the source device to a device credential (already true for device tokens) and refuse a login-token request that names a device it does not hold a socket for, or document the switch as protection against OTHER devices only |
| F-SEC-A3 | bug | Medium | Unknown task id gives 500 on `GET /tasks/{id}`, cancel, pause, resume, retry, deny; together with 403 for foreign tasks this is an existence oracle, and the 500 is logged with a traceback | `routes/tasks.py:60-77` (`task_manager.get` raises `TaskNotFoundError`, route expects `None`); run: 6 rows 500 | Catch `TaskNotFoundError`; return the same 404 for foreign and missing |
| F-SEC-A4 | vuln | Medium | `devices/ws/translate` and `devices/ws/permissions` are mounted, unauthenticated, uncapped WebSockets | `routes/devices.py:888-910`; run: both accepted without a token; translate buffers unbounded audio, permissions logs every frame | Delete both (nothing in the app uses them) or authenticate and cap |
| F-SEC-A5 | gap | Medium | Device-scoped credentials never die: `/devices/token/refresh` only reads the token's own claims, so a device token (a managed container's) is renewed forever, after the device row or the owner account is deleted | `routes/devices.py` `refresh_device_token`; run: refresh after device delete 200 with a new token, also after the user was deleted (ISS-0015 confirmed) | Refresh only if the device row exists, belongs to the token's user and the user exists |
| F-SEC-A6 | gap | Low | A device credential can read user-wide data that belongs to the owner's login: `GET /account/devices` (every device with its remote switches), `/plugins/catalog`, `/plugins/updates`, `/plugins/operations` | run: devA on B's device ids returned 200 for these | Restrict `device_path_allowed` to the token's own device where the answer is per device |
| F-SEC-A7 | gap | Medium | Login tokens are not revoked by account deletion or password change, and have no mandatory `exp`; a deleted account's token can still create rows (device, chat) and read list routes | run in 5.4 (first pass F1 said "needs verification": confirmed) | `token_version` claim and user lookup in `get_current_user`; `options={"require": ["exp"]}` |
| F-SEC-A8 | vuln | High | Privilege escalation to admin when `PAI_ADMIN_EMAILS` is set: registration compares e-mail case-sensitively, `_should_be_admin` lower-cases. Registering `Boss@Example.com` while `boss@example.com` exists returns `is_admin: true` and the new token passes admin routes | run: `adminesc.py` -> `attacker registers Boss@Example.com: 200 is_admin: True`, `/system/users` 200; `routes/auth.py:84-88,130-140` (ISS-0098 is the milder form) | Lower-case e-mail at registration and login (unique functional index on `lower(email)`), verify e-mail ownership for admin promotion |
| F-SEC-A9 | gap | Medium | No rate limit on login, password change or registration: 25 wrong logins accepted, no 429 (first pass F2) | run in 5.4 | Per-IP and per-account backoff |
| F-SEC-A10 | gap | Low | Admin can demote themselves, leaving no admin (ISS-0101) | run: `PATCH /system/users/{self}` `{"is_admin": false}` 200, `/auth/me` shows `is_admin: false` | Last-admin guard |
| F-SEC-A11 | mismatch | Low | A manifest capability declaring `risk: critical` with no permissions is not hard-denied (RiskPolicy needs a permission resource); CLAUDE.md says CRITICAL is a hard deny | run in 5.5 | Evaluate manifest risk in `authorize` even without permissions, or say "CRITICAL permissions" |
| F-SEC-A12 | gap | Low | User web pages and the admin shells carry no `Content-Security-Policy`, `X-Frame-Options` or `X-Content-Type-Options` (ISS-0100) | run: `GET /` and `/api/v1/account/settings` returned none of the three headers | Add a security-headers middleware |

## 7. Implementation Status

Verified by running (not by reading): every row of section 5. Not covered: a live device socket, PostgreSQL, real LLM planning, a spoken request through `WS /voice/stream` (only the origin policy path), the unmounted modules.

## 8. Known Limitations

- Bodies were empty or minimal, so routes that validate before they authorize (`422`) were re-sent with real bodies only for the 36 routes of the second pass; a route that checks ownership after a deep validation could still hide a gap.
- Agents, channels, transfers, terminal sessions and consent grants of B were not created (they need a live device or an LLM); their ownership checks were read, not run (`user_id` filters in the services).

## 9. Reproduction

Scripts live in the audit scratch folder (not in the repo): `matrix2.py` (matrix), `pass2.py` (valid bodies), `tokws.py`/`ws3.py`/`wsun.py` (tokens, WebSockets), `recon.py` (reconcile and header spoof), `adminesc.py` (admin escalation), `adv/test_adv*.py` (pipeline cases; run with `PYTHONPATH=tests/consent:tests/integration:<scratch>/adv .venv/bin/python -m pytest -p conftest -c /dev/null <file>`). Each starts the app with `isolated_config` on a temp directory.

## 10. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial matrix results | Deep audit pass |

## 11. References

[authorization_review.md](../09_api_and_server/authorization_review.md), [api_routes_and_middleware.md](../09_api_and_server/api_routes_and_middleware.md).
