# First-Run Server Setup

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-010 |
| Title | Ask for the PAI server on first run, and say when it cannot be reached |
| Module | [13 Frontend](README.md) |
| Status | Proposed |
| Implementation status | Not started (design and task list only) |
| Owner | Frontend |
| Created / Updated | 2026-12-13 / 2026-12-13 |
| Version | 0.1 |
| Related Documents | [Home and Command Center](home_command_center.md), [update-setup](../../docs/installation/update-setup.md), [TODO.md](../../TODO.md) |
| Related ADRs | none |
| Implementation References | existing: `frontend/lib/config/app_config.dart`, `frontend/lib/config/server_address.dart`, `frontend/lib/ui/profile/server_section.dart`, `frontend/lib/ui/auth/login_screen.dart`, `frontend/lib/auth/auth_service.dart`, `frontend/lib/app.dart` (`_applyServer`); `GET /api/v1/system/health` (`src/pai/api/routes/system.py`) |

## 2. Problem Statement

A fresh install points at `http://127.0.0.1:8000` (Linux) or `http://10.0.2.2:8000` (Android; that address only works in the
emulator). Users self-host, so no address can be built into a release. The first dev release showed the result: a new user
on a real phone cannot sign in and is never told why. The server editor exists (parsing, connection test, save, reset), but
only as a collapsed "PAI server" tile under the sign-in form, and a failed sign-in does not say the server is unreachable
(its text mentions `API_BASE_URL`, which a user cannot set).

## 3. Goals and Non-Goals

Goals: a new install asks for the server first; the address is checked (format, reachable, is PAI) before it is saved; a sign-in
that fails because the server cannot be reached says so and leads back to the setting; the saved address survives restarts and
updates (already true); developers can keep the built-in default with one tap.
Non-goals: a hosted rendezvous domain, mDNS discovery, one account across servers.

## 4. Design

Reuse `ServerSection` and add one gate (`PaiApp` decides the first screen):

1. `AppConfig.setupDone` (one new shared_preferences key `server.setup_done`; saving any server sets it; `markSetupDone()` for
   "use the default"). No saved server, no stored token and not done = `ServerSetupScreen`; otherwise unchanged.
2. `lib/ui/auth/server_setup_screen.dart`: heading, one sentence of why, `ServerSection` expanded, a "Use this computer's
   default (127.0.0.1:8000)" button for developers. A successful save runs `_applyServer` and the app continues to sign-in.
3. The connection test also reads `GET /api/v1/system/health` and requires `system == "Personal AI"`; otherwise "Reached a
   server, but it does not look like PAI". No backend change.
4. `AuthService` maps socket, timeout and DNS errors to a typed unreachable error; `LoginScreen` shows "Cannot reach <url>" with a
   "Change server" button that opens the tile. Other sign-in errors are unchanged.

Existing installs (a saved server or a token) skip the gate. Rejected: compiling `API_BASE_URL` into release builds (no single
address for self-hosted servers).

## 5. Security

Plain http to a LAN host is still only a warning (as now). The health check sends no credentials. Changing the server signs a
signed-in user out first (existing `_applyServer`); on first run nobody is signed in.

## 6. Error Handling

Format errors use the existing plain-words `ServerAddress` messages; unreachable and not-PAI are separate messages; nothing is
saved until the test passes or the user confirms through the existing dialog.

## 7. Testing

Widget tests: first run shows the setup screen; a valid reachable address (fake HTTP) leads to sign-in; "use default" marks done
and shows sign-in; a saved server or a token skips the screen; an unreachable sign-in shows the button. Unit: `AppConfig.setupDone`
and the health parse. Widget tests that pump `PaiApp` must set the preference first.

## 8. Known Limitations and Future Work

Task list (working notes, kept outside the repo): S1 `AppConfig.setupDone`; S2 the PAI check in the connection test; S3 the setup
screen and gate; S4 the unreachable error and button; S5 this record's status and the INDEX/COVERAGE rows, plus fixing the stale
`.env` paragraph in `docs/getting_started/local-development.md` (it says the app reads `API_BASE_URL`/`WS_URL` from
`frontend/lib/.env`; the code uses `String.fromEnvironment` only). Later (own design): S6 a QR code or `pai://connect?server=<url>`
link shown by the admin panel and the web chat page so nothing is typed (needs an Android intent filter, a Linux handler and a
scanner dependency).

## 9. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-13 | 0.1 | Proposed after the first dev release (audit and design only) |
