# User Accounts and Settings

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-API-005 |
| Title | Registration, login, profile, password, personalization, web pages |
| Module | [09 API and server](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented with gaps. Verified: `tests/server/test_account_and_remote_access_api.py` (13 tests passed within the 297) |
| Owner | API / server |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [authorization_review.md](authorization_review.md), [../08_security/authentication_and_tokens.md](../08_security/authentication_and_tokens.md), [../03_device_management/device_enrollment_and_credentials.md](../03_device_management/device_enrollment_and_credentials.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/api/routes/{auth,account}.py`, `src/pai/users/profile.py`, `src/pai/storage/models.py` (`UserModel`), `src/pai/storage/repositories/user.py`, `src/pai/api/user/*.html`, `src/pai/security/tokens/auth.py` |

## 2. Problem Statement

Users sign up, sign in from app and web, manage their profile and tell PAI about themselves, without that text becoming a prompt-injection channel.

## 3. Current Implementation

### 3.1 Auth routes (`/api/v1/auth`)
- `POST /register` (public): e-mail + password (8-72 chars). 409 on duplicate. **The first user in an empty table becomes admin**; `PAI_ADMIN_EMAILS` (comma list) promotes at register and at the next login. Returns a token. Anyone who can reach the server can create an account (no invite, no switch). The "is first user" check is count-then-insert without a lock: two simultaneous first registrations can both become admin (needs verification; the unique e-mail index does not prevent it).
- `POST /login` (public): constant 401 text for unknown e-mail and wrong password; emits `user.login`/`user.login_failed` bus events (domain only); sets cookie `access_token` (`httponly`, `secure`, `samesite=lax`, `max_age` 3600, path `/`) and returns the bearer token. Token lifetime is `PAI_JWT_EXPIRES_MINUTES` (default 7 days) so the cookie (1 h) expires long before the token (7 days). **No rate limit or lockout** (`grep` finds none in `api/` or `security/`). Failed login logs the e-mail in clear at WARNING (`auth.py` "Login failed for email=..."), and a DEBUG line logs it on every attempt.
- `GET /login`: static login page (public). `GET /me` (U).
- Password hashing: bcrypt in a thread (`ahash_password`, `averify_password`); the 72 byte bound is bcrypt's.
- Tokens: HS256, claims `sub`, `iat`, `exp`; no `jti`, no password version, no revocation. `decode_access_token` never touches the DB.

### 3.2 Account routes (`/api/v1/account`, all U except the two page shells)
`GET/PATCH /profile` (display_name <=80, IANA timezone validated with `ZoneInfo`, locale regex; empty string clears), `POST /password` (verifies the current password, new <> old, 8-72; publishes `user.password_changed`; does **not** invalidate existing tokens), `GET/PUT/DELETE /personalization`, `GET /usage`, `GET /devices` (with the four remote switches), `GET /plugins` (user switches), `GET /activity`, `GET /settings` and `/help` (public static pages; `/settings` also at `GET /settings` redirect).

### 3.3 Personalization (`users/profile.py`)
`Personalization` (pydantic, `extra="forbid"`): preferred name, occupation, about (1000), tone, detail, lists (30 items x 60 chars). Every string passes `clean()`: control characters, `<<<`/`>>>` boundary markers removed, whitespace collapsed, clipped. `profile_block()` renders one bounded block (max 1400 chars) as DATA inside a boundary for the prompt; `UserProfileService` caches per user for 60 s and `invalidate()` is called after profile/personalization writes (not after admin edits of a user). Tested: `test_personalization_roundtrip_is_private_sanitised_and_clearable`, `tests/users/test_profile.py` (6 passed, run 2026-12-11), `tests/prompts/test_chat_reply_prompt.py`.

### 3.4 Admin-side user management
Create/patch/delete in `routes/system.py` (admin). Patch can change e-mail, password, `is_admin` (no self-demotion guard); password reset does not revoke tokens. Delete: refuses self; unregisters the user's devices and removes `user_plugins`; the user row is deleted; chat sessions cascade only where FKs are enforced (PostgreSQL); tasks, schedules, consent grants, notes, watches, agent runs, managed server record (FK cascade on PostgreSQL), documents, memory stay (see [storage_and_migrations.md](storage_and_migrations.md)). Capability cache invalidated.

### 3.5 Web pages (`api/user/`)
`login.html`, `settings.html` (1204 lines), `chat.html`, `help.html`, `home.html`, `site.css`, `web-device.js`: static shells, public, no data. Tokens held in `sessionStorage`/`localStorage` by inline scripts; **none of these pages is served with a Content-Security-Policy** (the admin SPA is). Pages register the browser as a "Web" device through `web-device.js`.

## 4. Status with evidence

Confirmed in code and tests: per-user isolation of profile/personalization, password change verification, public static pages carry no user data. Not covered by tests: register/login flows themselves in `tests/server` (they are used by harness helpers only), admin user delete cascade, first-user admin race, login failure behaviour.

## 5. Known Limitations (see authorization_review.md for severity)

Token not checked against the DB (deleted or demoted-to-nothing users keep a valid token up to 7 days; admin demotion is immediate for admin routes because those read the DB); no revocation on password change; no login throttling; open registration; orphaned data on delete; no CSP on user pages; `/auth/refresh|forgot-password` public but not implemented (CLAUDE.md notes "no refresh flow yet"). Since 2026-12-16 a forgotten password is reset with a one-time code the admin issues ([PAI-SEC-013](../08_security/admin_password_reset.md)).

## 6. Tests

`tests/server/test_account_and_remote_access_api.py`, `tests/server/test_usage_limit_api.py`, `tests/admin/test_admin_api.py` (user admin), `tests/users/test_profile.py`, `tests/prompts/test_chat_reply_prompt.py`.

## 7. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial audit document | Design documentation pass |
| 2026-12-13 | 1.1 | `GET /account/devices` now returns `AccountDevicesOut` (a Pydantic model, same keys as before) and each device carries `status` (`DeviceStatus`: online, offline, connecting, error, unknown) next to the boolean `connected`; additive, no key removed. Test: `tests/server/test_account_and_remote_access_api.py` (the status follows the device manager through register and 5 minutes of silence) | Home / Devices UI needs the real state (PAI-FE-008) |

## Deep audit 2026-12-11

- **ISS-0098 CONFIRMED and worse (High):** with `PAI_ADMIN_EMAILS=boss@example.com`, registering `Boss@Example.com` after `boss@example.com` exists returns 200 `is_admin: true` and the token passes `GET /system/users` (run `adminesc.py`). The duplicate check is case-sensitive, `_should_be_admin` lower-cases (`routes/auth.py:84-88,130-140`). Login looks up the exact e-mail, so the two accounts do not collide.
- **ISS-0101 CONFIRMED:** an admin can demote themselves (`PATCH /system/users/{self}`, 200), leaving no admin.
- **ISS-0102 CONFIRMED** by reading `routes/auth.py:183,197`.
- Password change does not revoke tokens (run); admin deletion of a user leaves their token usable on most list routes (run).
| 2026-12-13 | 1.2 | The public landing page (`home.html`) now leads with "All you need is one" and has What PAI can do (Know / Build / Control / Automate), How it works, Devices and Get started sections; sign-in and sign-up are unchanged. Copy only (PAI-FE-008 T11). Tests: `tests/server/test_landing_page.py` | Home / command-center work |
| 2026-12-13 | 1.3 | The web chat page's empty chat also shows **Try asking** (starter goals; goals that need an enabled built-in plugin say "Needs X. Turn it on in Settings.", goals that need a device plugin are left to the app) and **Saved prompts** (list, a Save button beside Send, delete, `{blank}` form), matching the app's Home. Everything only fills the input; nothing is sent by itself. New static `/prompt-tools.js` (public like the other page scripts; `tests/admin/js/prompt_tools.test.mjs` keeps its goal list equal to the app's). Checked by rendering the page in headless Chromium against stubbed API responses (PAI-FE-008 T15) | Home / command-center work |
| 2026-12-22 | 1.2 | ISS-0098: `security.authentication.allow_registration` (default true = unchanged). Off: `POST /auth/register` answers 403 except for the very first account (bootstrap admin). Read from the running settings, so a change needs a restart. Test: `tests/security/test_account_lifecycle_issues.py` | Open self-registration could not be closed |
| 2026-12-23 | 1.4 | ISS-0433: the auth endpoints no longer reveal which e-mails have an account. With registration closed, `POST /auth/register` answers the same 403 for every e-mail (the switch is checked before the e-mail lookup; the first account is still allowed). `POST /auth/login` checks an unknown e-mail against a dummy bcrypt hash, so it takes as long as a wrong password and answers the same 401. Test: `tests/security/test_account_enumeration.py` | Account enumeration from the internet (pai.chethan.dev review) |
| 2026-12-23 | 1.5 | PAI-SEC-016: new accounts can wait for admin approval (`registration_approval`), admin-issued invite codes work in every mode, `users.status`, `GET /auth/registration`, rate-limited register, admin Registrations tab. See [registration_approval_and_invites.md](../08_security/registration_approval_and_invites.md) | Owner: open registration without misuse |
| 2026-12-23 | 1.6 | ISS-0446 fixed: the user web pages (sign-in, home, chat, Settings, Help) kept the login token in `sessionStorage`, which is per tab, so every new tab asked for the password again. They now keep it in `localStorage` (shared by every tab of the browser profile, like the admin panel), read it from there first, and `site-header.js` reloads other tabs when the token is removed so signing out in one tab signs out all. It lasts until sign-out or token expiry (`PAI_JWT_EXPIRES_MINUTES`). Test: `tests/server/test_web_quiet_pages.py` (`test_the_sign_in_is_kept_where_every_tab_of_the_browser_sees_it`, `test_signing_out_in_one_tab_signs_out_the_others`) | New tab asked to sign in again |
| 2026-12-23 | 1.7 | ISS-0447 fixed: the home page's sign-in form (`/`) did not handle two-step verification: it stored the missing `access_token` of a `two_factor_required` answer and opened the chat, so an account with two-step on could not sign in there. It now shows a code field and finishes with `POST /auth/login/two-factor` (wrong code: message, expired or too many tries: back to the password), never stores a missing token, drops a stored `"undefined"`, and tells a waiting (approval) account why it has no session. Test: `tests/server/test_web_quiet_pages.py::test_the_home_page_sign_in_asks_for_the_two_step_code` | Home page sign-in skipped the two-step code |
| 2026-12-23 | 1.8 | ISS-0448 fixed: `/chat` opened signed out flashed the chat before going to the sign-in card. A `<head>` script now redirects before the first paint when no token is stored and hides the page until the server accepts the token; Settings and Help also ignore a token stored as `"undefined"`. Settings, the admin panel and the terminal page already started hidden or showed their own sign-in, so they did not flash. Test: `test_the_chat_page_leaves_before_it_is_painted_when_signed_out`, `test_a_token_stored_as_undefined_is_no_sign_in` | Chat flashed before the sign-in redirect |
| 2026-12-23 | 1.9 | ISS-0449 fixed: the sign-in page showed its form to a visitor already signed in. It now checks a stored token first (form hidden meanwhile): accepted = straight to `/chat`, expired = dropped and the form shown, server unreachable = form shown. Test: `test_the_sign_in_page_sends_a_signed_in_visitor_to_the_chat` | Sign-in page ignored an existing sign-in |

## Change 2026-12-22 (low-severity batch)

ISS-0101: `PATCH /system/users/{id}` refuses to remove admin rights from the last administrator (409). Test: `tests/security/test_login_token_revocation.py`.
