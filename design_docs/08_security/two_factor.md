# Two-Step Verification (TOTP)

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-SEC-015 |
| Title | Two-step verification: authenticator-app codes (RFC 6238) and recovery codes at sign-in |
| Module | [08 Security](README.md) |
| Status | Approved |
| Implementation status | Implemented |
| Owner | Security module (no named owner) |
| Created / Updated | 2026-12-17 / 2026-12-17 |
| Version | 1.4 |
| Related Documents | [authentication_and_tokens.md](authentication_and_tokens.md), [admin_password_reset.md](admin_password_reset.md), [audit_log.md](audit_log.md), [admin_audit_log_screen.md](admin_audit_log_screen.md), [../03_device_management/device_enrollment_and_credentials.md](../03_device_management/device_enrollment_and_credentials.md), [../13_frontend/ui_redesign.md](../13_frontend/ui_redesign.md) |
| Related ADRs | none |
| Implementation References | `src/pai/security/two_factor.py`, `src/pai/api/routes/two_factor.py`, `src/pai/api/routes/auth.py` (`login`, `login_two_factor`), `src/pai/api/routes/system.py` (`admin_two_factor_reset`), `src/pai/api/dependencies.py` (`get_current_admin`), `src/pai/security/tokens/auth.py` (`decode_access_token`), `src/pai/api/admin/static/js/main.js`, `js/two_factor_model.js`, `js/views/users.js`, `src/pai/api/user/login.html`, `src/pai/api/user/settings.html`, `frontend/lib/auth/two_factor.dart`, `frontend/lib/ui/auth/two_factor_code_screen.dart`, `frontend/lib/ui/profile/two_factor_section.dart` |

## 2. Problem Statement

A PAI account was protected by its password alone, while the account can run shell commands, open a terminal on the
owner's devices and (for an admin) change every setting. The quiet admin boards include a code step at sign-in
(AdminTwoFactor, ISS-0369) that had no backend. A stolen or reused password gave full access.

## 3. Goals and Non-Goals

### Goals
- An optional second step per account: a 6-digit time-based code from any standard authenticator app (RFC 6238,
  SHA-1, 30 s, 6 digits), or one of ten single-use recovery codes.
- No outside service, no SMS, no e-mail; a stdlib implementation checked against the RFC test vectors.
- The secret is shown only during setup and stored encrypted; recovery codes are stored hashed.
- Guessing is bounded (5 wrong codes per 5 minutes) and an observed code cannot be replayed.
- An admin can reset a user's two-step verification (lost phone), audited; a server can require it for admins.
- Every client: admin panel (quiet + HUD), user web pages, Flutter app (quiet + HUD).

### Non-Goals
- WebAuthn / passkeys, push approvals, SMS.
- Two-step verification for device credentials: device-scoped tokens and enrollment (PAI-DEV-004) are unchanged.
- Remembering a browser ("don't ask again on this device").

## 4. Current Implementation

- **Code** (`pai.security.two_factor`): `hotp` / `totp` (RFC 4226 / 6238), `match_totp` accepts the current step
  and one step either side (`DRIFT_STEPS = 1`) and returns the matched step; `users.two_factor_last_step` stores the
  last accepted step and any code at or before it is refused, so a code works once. `check_code` tries the app code,
  then a recovery code (`XXXX-XXXX`, the password-reset alphabet; stored as SHA-256 of `<user_id>:<code>`, struck off
  when used).
- **Secret at rest**: Fernet (`cryptography`), key derived from `SECURITY__ENCRYPTION_KEY`
  (`sha256("pai-two-factor:" + key)`, `configure_encryption_key` in `create_app`). A secret that no longer decrypts
  (key changed) fails closed with an error log; the admin reset is the way back.
- **Columns** (`users`): `two_factor_secret` (encrypted), `two_factor_enabled_at` (epoch s, null = off),
  `two_factor_recovery` (hash list), `two_factor_last_step`; added by `storage/migrations.py`.
- **Enrolment** (`/api/v1/account/two-factor`, signed in): `GET` status; `POST /setup {password}` returns the
  grouped key and the `otpauth://totp/PAI:<email>?...` link (only while off); `POST /confirm {code}` turns it on and
  returns the ten recovery codes once; `POST /disable {password, code}`; `POST /recovery-codes {password, code}`
  replaces them. Wrong codes count towards the same limit as sign-in. Enable, disable and new codes are audited
  (`TWO_FACTOR_ENABLED|DISABLED|RECOVERY_CODES`).
- **Sign-in**: `POST /auth/login` with the right password and two-step on returns
  `{two_factor_required: true, challenge_token, methods, expires_in: 300, email}` and no token or cookie. The
  challenge is a JWT with `typ=2fa`, 5 minutes. `POST /auth/login/two-factor {challenge_token, code}` (public)
  returns the normal `TokenResponse` and cookie. Refusals: 401 `challenge_expired` (bad, expired, issued before the
  account's `tokens_valid_after`, or two-step no longer on), 401 `invalid_code`, 429 `too_many_attempts`
  (`ResetAttempts(limit=5, window=300 s)` per user, in memory, `context.two_factor`).
- **Tokens**: `decode_access_token` refuses any token carrying a `typ` claim, so neither a challenge nor a device
  token is accepted as a login token.
- **Admins**: `security.authentication.require_two_factor_for_admins` (default false, read from the running
  settings). While on, every admin route answers 403 `two_factor_setup_required` until the admin turns it on (the
  account routes stay open for that), and an admin cannot turn it off (403 `two_factor_required_for_admins`).
  `POST /system/users/{id}/two-factor/reset` (admin) clears it, signs the user's sessions out, and is audited
  (`TWO_FACTOR_RESET`, `target_user`, `was_on`). The Users page shows a "2-step" chip and the reset button; the
  Audit log screen lists the four events under Users.
- **Clients**: admin sign-in has the AdminTwoFactor code step (six boxes in quiet, one field in HUD, recovery code
  link) and a "set it up first" page; the user web sign-in and the Settings page sign-in have a code step and the
  Settings Security panel turns it on/off (QR code, key and link: the setup answer carries `qr_image`, a
  `data:image/svg+xml` QR of the `otpauth://` link drawn on the server with `segno`, so the secret never goes to an
  outside QR service); the Flutter app shows `TwoFactorCodeScreen` after the
  password and Settings › Security › Two-step verification (QR via `qr_flutter`, key, recovery codes, disable).

### Limitations and known issues
- `pai-device` signs in with e-mail and password; with two-step on it cannot (it stops with a clear message).
  Devices for such an account must be added from the app (enrollment token). ISS-0377.
- The wrong-code counter is per process and lost on restart, like the terminal and reset-code counters.

## 5. Proposed Design

As implemented (section 4).

## 6. Design Alternatives

- `pyotp`: not a dependency; the algorithm is 20 lines and the RFC vectors are in the tests.
- Returning a token with a "half signed in" scope instead of a challenge: every route would have to check the scope;
  a separate `typ` that `decode_access_token` refuses is fail-closed by construction.
- Storing the secret in clear like other columns: one database leak would give every second factor away.

## 7. Implementation Plan

Done in one change (feat/two-factor): backend module + routes + columns, tests, admin panel, user web pages, Flutter
app, docs.

## 8. Implementation Status

Implemented 2026-12-17.

## 9. Testing and Validation

- `tests/security/test_two_factor.py`: RFC 4226 / 6238 vectors, drift ±1 only, replay refused, encrypted secret,
  enrolment and confirm, login challenge then token, wrong-code limit (429), expired/forged/stale challenge, recovery
  code once only, disable needs password + code, admin reset (audited, sessions ended), admin requirement (403 on
  admin routes, cannot disable), a challenge is not a login token.
- `node --test tests/admin/js/two_factor_model.test.mjs` (code boxes, recovery normalisation, messages).
- `flutter test test/ui/two_factor_test.dart` (code step, recovery code, expired challenge, settings enrol/disable,
  both looks, quiet goldens `quiet_two_factor_*`).

## 10. Known Limitations and Future Work

A device cannot use a password when two-step verification is on: it signs in with a one-time code from the web page Settings > Devices ([device enrollment](../03_device_management/device_enrollment_and_credentials.md)); the app does not show that code yet (ISS-0377). Passkeys.

**Wrong-code back-off kept on the account (ISS-0443, 2026-12-23).** Besides the in-memory 5-per-5-minutes counter, the
sign-in code step counts wrong codes on the user row (`users.two_factor_failures`, `two_factor_locked_until`): every 5th
wrong code in a row locks it for 5 minutes, doubling with each lock up to 24 hours (`two_factor.record_wrong_sign_in_code`,
`sign_in_locked_for`), so a restart no longer hands a guesser a fresh budget. Each lock is audited
(`two_factor_locked`, "Two-step sign-in locked after wrong codes", with the client address). A right code resets both; so
does an admin's two-step reset (the recovery path for a locked-out owner). Someone who already has the password can still
keep the real user's code step locked; that needs the password, so the owner changes it. The account settings routes
(set up, turn off, new recovery codes) keep only the in-memory counter: they need a signed-in session already.

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-17 | 1.0 | First version, implemented |
| 2026-12-23 | 1.1 | Persistent wrong-code back-off at sign-in (doubling locks up to 24 h, audited), ISS-0443 |
| 2026-12-23 | 1.2 | QR code on the web Settings page: `qr_image` in the setup answer (`two_factor.qr_image`, `segno`, error correction M, 4-module border, black on white). Test: `tests/security/test_two_factor.py` (picture = the link's QR, shown in the setup answer). ISS-0377 narrowed to device sign-in |
| 2026-12-29 | 1.3 | Devices sign in with a one-time code from the web Settings page (ISS-0377) |
| 2026-12-29 | 1.4 | Web sign-in: after a right password the home, `/auth/login` and Settings pages show only the code step, like the admin panel. One shared script (`api/user/code-step.js`, served at `/code-step.js`); six digits are sent without pressing Verify (ISS-0472) |

## 12. References

RFC 4226 (HOTP), RFC 6238 (TOTP), Google Authenticator key URI format.
