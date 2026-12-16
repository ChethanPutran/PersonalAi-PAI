# Admin Password Reset Codes

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-013 |
| Title | Forgot password: a one-time reset code issued by the admin |
| Module | [08 Security](README.md) |
| Status | Approved |
| Implementation status | Implemented |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-16 / 2026-12-16 |
| Version | 1.0 |
| Related Documents | [authentication_and_tokens.md](authentication_and_tokens.md), [audit_log.md](audit_log.md), [../09_api_and_server/user_accounts_and_settings.md](../09_api_and_server/user_accounts_and_settings.md), [../13_frontend/ui_redesign.md](../13_frontend/ui_redesign.md) |
| Related ADRs | none |
| Implementation References | `src/pai/security/password_reset.py`, `src/pai/api/routes/auth.py` (`reset_password`), `src/pai/api/routes/system.py` (`admin_password_reset_code`), `src/pai/api/admin/static/js/views/users.js`, `src/pai/api/admin/static/js/password_reset_model.js` |

## 2. Problem Statement

A user who forgets the password had no way back in: PAI sends no e-mail, `/auth/forgot-password` and `/auth/reset-password`
were on the public list but implemented nowhere (ISS-0096), and the only fix was the admin typing a new password for the
user in the Users page (the admin then knows it). The app's new sign-in screen (PAI-FE-011) has a "Forgot password?" link
that needs something to lead to.

## 3. Goals and Non-Goals

### Goals
- The user chooses the new password; the admin never learns it.
- No e-mail, SMS or outside service (owner decision 2026-12-16: "Admin resets it").
- A code that is short-lived, works once, is never stored or logged in clear, and cannot be guessed online.
- Every wrong answer looks the same, so the route does not reveal which e-mails have accounts.

### Non-Goals
- Self-service reset without the admin (needs e-mail; `/auth/forgot-password` stays unimplemented).
- Resetting the admin's own forgotten password when there is no other admin (use the database or `PAI_ADMIN_EMAILS` with a new account).

## 4. Current Implementation

- **Issue** (admin): `POST /api/v1/system/users/{user_id}/password-reset-code` -> `{"code": "XXXX-XXXX", "expires_at": "<ISO UTC>"}`.
  Admin only (`get_current_admin`, 403 otherwise), 404 for an unknown account. The code is 8 symbols from a 31-symbol
  alphabet without look-alikes (`0 O 1 I L`), about 40 bits. Stored as SHA-256 of `<user id>:<code>` in
  `users.password_reset_hash` with `users.password_reset_expires_at` (epoch seconds); both columns are added by
  `upgrade_schema` on SQLite and PostgreSQL. A new code overwrites the previous one. Audited as
  `password_reset_code_issued` (admin, target account, expiry; never the code).
- **Use** (public): `POST /api/v1/auth/reset-password` `{email, code, new_password}` -> `{"ok": true}`. On the
  `AuthMiddleware` public list (it already was). The code may be typed in any case, with or without the dash or blanks.
  - Unknown e-mail, wrong code, replaced, used or expired code: 400 `invalid_or_expired_code`, the same body; the hash
    comparison runs for unknown e-mails too (`hmac.compare_digest`).
  - Five wrong tries for one e-mail inside 15 minutes: the fifth and every try in the rest of the window answer 429
    `too_many_attempts`, and the fifth voids the account's current code (the admin must issue a new one).
  - New password: the register rules (8 to 72 characters, then `ahash_password`); a weak one is 422 and does NOT spend the code.
  - Success: the new hash is saved, the code is cleared (works once), `tokens_valid_after` is set (every older login
    token dies, like a password change, F-SEC-A7), the login throttle for that e-mail is cleared. Events
    `user.password_reset` / `user.password_reset_failed` go on the bus (ids and e-mail domain only).
- **Lifetime**: `security.authentication.password_reset_code_minutes` (default 30, 5 to 1440; restart to change).
  `PasswordResets` on the app context holds the lifetime, the wall clock (replaceable in tests) and the failure counter.
- **Admin panel**: Users page, lock button per account, "Reset password?" confirmation, then a dialog showing the code
  once with a Copy button and a sentence naming the account, the minutes left and the one-time rule
  (`password_reset_model.js`).
- **App**: the "Forgot password" screen (PAI-FE-011 phase 7) tells the user to ask the admin for a code, then sends
  e-mail + code + new password to the public route.

### Limitations and known issues
- The failure counter is per process and lost on restart (like the login throttle); the code's own expiry still bounds a guesser.
- An admin can issue a code for another admin's account (admins are trusted with accounts already: they can set passwords directly).
- `/auth/refresh` and `/auth/forgot-password` are still public names without routes (ISS-0096, narrowed).

## 5. Proposed Design

As built (section 4).

## 6. Design Alternatives

- E-mailed reset links: needs an SMTP service PAI does not have; rejected by the owner.
- The admin types a new password (existing PATCH): kept, but the admin then knows the password.
- Storing the code with bcrypt: unnecessary for a 30-minute, 5-try code and it would slow every wrong answer; SHA-256 salted with the user id is enough.

## 7. Implementation Plan

| Step | Task | Status | Reference |
|---|---|---|---|
| 1 | Code helpers, failure counter, lifetime | Done | `security/password_reset.py` |
| 2 | Columns + migration | Done | `storage/models.py`, `storage/migrations.py` |
| 3 | Admin route + audit event | Done | `routes/system.py`, `audit/models.py` |
| 4 | Public reset route | Done | `routes/auth.py` |
| 5 | Admin Users page action | Done | `views/users.js`, `password_reset_model.js` |
| 6 | App "Forgot password" screen | In progress (separate branch) | PAI-FE-011 |

## 8. Implementation Status

Implemented 2026-12-16 (branch feat/admin-password-reset-code).

## 9. Testing and Validation

`tests/security/test_password_reset_code.py` (9 tests): code format and loose typing, hash bound to the account,
attempt window, lifetime; on the real app: reset once then the code is spent, old sessions end and the old password
fails; wrong / unknown / replaced codes give the same answer; an expired code (moved clock) is refused; a weak password
is 422 and keeps the code; five wrong tries give 429 and void the code; non-admin 403, no token 401, unknown user 404;
the audit event has the target and never the code. `node --test tests/admin/js/password_reset_model.test.mjs`.

## 10. Known Limitations and Future Work

See section 4. Self-service reset needs an outbound e-mail service first.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-16 | 1.0 | Initial document | Forgot password in the redesigned sign-in (owner decision: admin resets it) |

## 12. References

`CLAUDE.md` Security Notes, "Forgotten passwords".
