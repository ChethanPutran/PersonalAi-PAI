# Registration: Admin Approval and Invite Codes

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-016 |
| Title | Who may create an account: open, admin approval, invite only, and one-time invite codes |
| Module | [08 Security](README.md) |
| Status | Approved |
| Implementation status | Implemented |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-23 / 2026-12-23 |
| Version | 1.0 |
| Related Documents | [authentication_and_tokens.md](authentication_and_tokens.md), [admin_password_reset.md](admin_password_reset.md), [audit_log.md](audit_log.md), [../09_api_and_server/user_accounts_and_settings.md](../09_api_and_server/user_accounts_and_settings.md) |
| Related ADRs | none |
| Implementation References | `src/pai/security/registration/` (`rules.py`, `service.py`, `models.py`), `src/pai/common/enums/account.py`, `src/pai/storage/repositories/invite.py`, `src/pai/api/routes/auth.py` (`register`, `login`, `registration_info`), `src/pai/api/routes/admin_registrations.py`, `src/pai/security/tokens/login_revocation.py`, `src/pai/api/admin/static/js/views/registrations.js`, `src/pai/api/admin/static/js/registrations_model.js`, `src/pai/api/user/login.html`, `frontend/lib/auth/`, `frontend/lib/ui/auth/login_screen.dart` |

## 2. Problem Statement

Registration was either open to anyone (`security.authentication.allow_registration: true`) or closed (ISS-0098). On a
server reachable from the internet, open registration lets anyone create an account and spend the owner's model budget;
closed registration means the admin has to type a password for every new person. PAI sends no e-mail, so e-mail
verification is not an option.

## 3. Goals and Non-Goals

### Goals
- Let the admin decide who joins without knowing anyone's password.
- Two ways, usable together (owner decision 2026-12-23: "build both"): an account registered without a code waits for
  the admin's approval; a one-time invite code from the admin makes the account work at once, in every mode.
- A waiting account gets no token and none of its tokens count.
- Bound what a script can do to the public route: no endless queue, no online code guessing.
- Admin panel tab for both, a status on the Users page, and the sign-up forms (web, app) that understand both.

### Non-Goals
- E-mail verification or e-mailing invites (no outbound e-mail).
- Keeping rejected accounts as a block list: rejecting deletes the account; the rate limit and the queue cap bound a re-try.

## 4. Current Implementation

- **Mode** (`rules.mode_from_settings`, from the running settings): `allow_registration: false` = `invite_only`;
  `true` + `registration_approval: true` = `approval`; `true` alone = `open` (the default, unchanged). Public
  `GET /api/v1/auth/registration` -> `{"mode": ...}` (on the `AuthMiddleware` public list) so forms can label the code.
- **Register** (`POST /api/v1/auth/register`, optional `invite_code`):
  - a code that works (unused, not expired, and the invite's address if it has one) -> 200 + token, account active, invite
    marked used by the new account in the same transaction;
  - a code that does not work -> 400 `invalid_invite_code` (also in open mode: a code given is never silently ignored);
  - no code: `open` -> 200 + token; `approval` -> 202 `{"pending_approval": true, "email"}`, no token, account stored with
    `users.status = "pending"`, every admin gets a `registration` entry in the notification feed; `invite_only` -> 403
    `Registration is closed on this server` (text unchanged for old clients). The first account is always active.
  - 429 `too_many_attempts`: 10 refused or waiting registrations from one client address within an hour
    (`REGISTER_ATTEMPTS_PER_ADDRESS`, counter on `app.state.register_attempts`, per process), or 25 accounts already
    waiting (`MAX_PENDING_ACCOUNTS`). An account that works at once (open mode, a valid invite) is not counted, so open
    registration keeps its old, unlimited behaviour (a shared test app registering many accounts showed the difference).
- **Sign in**: a right password on a waiting account -> 403 `account_pending` (a wrong one is still the plain 401, so
  the state is told only to whoever knows the password). The login token guard (`make_state_of`) treats a waiting
  account like a deleted one, so a token for it is refused on every HTTP route and WebSocket.
- **Invite codes**: 12 symbols from the reset-code alphabet (no look-alikes), shown `XXXX-XXXX-XXXX`, about 60 bits;
  typed in any case, with or without dashes. Only SHA-256 of the normalized code is stored
  (`registration_invites.code_hash`), with optional `email` (normalized) and `note` (80 characters), `created_by`,
  `expires_at`, `used_at`, `used_by`. Lifetime `security.authentication.invite_code_days` (default 7, 1 to 90) or the
  admin's choice per code.
- **Admin API** (`/api/v1/admin/registrations`, admin only, audited through `AdminService.audit`, never the code):
  `GET` (mode, default days, queue cap, waiting accounts, newest 100 invites with state active / used / expired and the
  e-mail of the account that used each), `POST /invites` (`{email?, note?, days?}` -> 201 `{code, invite}`: the only
  time the code is shown), `DELETE /invites/{id}` (unused only; a used invite stays as the record, 404),
  `POST /{user_id}/approve` (404 unless waiting). Rejecting is `DELETE /system/users/{id}` (the full account purge).
  `GET /system/users` and the admin summary carry `status` / `users_pending`.
- **Admin panel**: Manage > Registrations (badge = accounts waiting): how people join (mode and the settings that give
  it; a warning while open), Waiting for approval (Approve / Reject), Invites (Create invite dialog with address, note and
  days; the code once with Copy; Withdraw). Users page: "Waiting for approval" chip and an Approve button.
- **Web sign-up** (`login.html`): an invite code field labelled from the mode, a 202 shows "waiting for an admin" and
  switches to sign in; the refusals above get plain messages.
- **App** (Flutter): the same on the register screen (`AuthService.register`, `login_screen.dart`).
- **Schema**: `users.status` (VARCHAR(16), default `active`, added by `upgrade_schema`); table `registration_invites`
  (`create_all`).

### Limitations and known issues
- The limit uses the real client address (`pai.api.client_address`, `api.trusted_proxies`, ISS-0436). Behind a proxy that
  is not listed there every caller shares one address and the 10-per-hour limit becomes server-wide: a flood of wrong
  codes or waiting accounts would then block real sign-ups (invite holders included) for the rest of the hour.
- Counters are per process and reset by a restart (like the login throttle).
- The mode is read from the running settings; changing it in Settings takes effect as `allow_registration` always did.

## 5. Proposed Design

As built (section 4).

## 6. Design Alternatives

- E-mail verification: no outbound e-mail in PAI (owner decision under ISS-0098).
- Waiting accounts that can sign in to a "waiting" page: needs a status check in every route and client screen; refusing
  the token is one check in the login and one in the token guard.
- A `rejected` status instead of deleting: keeps rows nobody needs; the address can be re-used by the real owner later.
- Invite codes bound to the bcrypt slow hash: unnecessary at 60 bits behind a rate limit; equality lookup on SHA-256 keeps
  the lookup indexable.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Rules, enums, config keys | Done | `security/registration/rules.py`, `common/enums/account.py`, `config/models/security.py` |
| 2 | Column, table, repositories | Done | `storage/models.py`, `storage/migrations.py`, `storage/repositories/invite.py`, `user.py` |
| 3 | Register / login / token guard | Done | `routes/auth.py`, `tokens/login_revocation.py` |
| 4 | Admin API, feed entry, audit | Done | `routes/admin_registrations.py`, `security/registration/service.py`, `notifications/feed.py` |
| 5 | Admin panel tab + Users page | Done | `views/registrations.js`, `registrations_model.js`, `views/users.js`, `main.js` |
| 6 | Web sign-up page | Done | `api/user/login.html` |
| 7 | App register screen | Done | `frontend/lib/auth/auth_service.dart`, `frontend/lib/ui/auth/login_screen.dart` |

## 8. Implementation Status

Implemented 2026-12-23 (branch feat/registration-invites-approval).

## 9. Testing and Validation

- `tests/security/test_registration_rules.py`: modes from the settings, status without a code, code format and loose
  typing, days range, invite states, an expired invite refused (moved clock), a waiting account's token refused.
- `tests/security/test_registration_approval_invites.py` (real app): the public mode route for every setting pair;
  approval flow (202, no token, 403 `account_pending`, wrong password still 401, admin list, users status, feed entry,
  approve then sign in, approve twice 404); reject deletes; an invite works once while closed and in any spelling;
  an invite skips the queue; an address-bound invite refuses another address and a wrong code is refused in open mode;
  revoke, and a used invite cannot be revoked; admin-only routes; wrong codes and waiting accounts use up the
  per-address limit; open registration is not limited; the queue cap.
- `tests/security/test_account_lifecycle_issues.py` (ISS-0098) still passes unchanged.
- `node --test tests/admin/js/registrations_model.test.mjs`; Flutter tests under `frontend/test/` for the register screen.

## 10. Known Limitations and Future Work

See section 4.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-23 | 1.0 | Initial document | Owner: open registration without misuse; build approval and invites |

## 12. References

`CLAUDE.md` Security Notes, "Registration"; ISS-0098.
