# Device Enrollment and Credentials

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-004 |
| Title | Single-use enrollment and device-scoped tokens |
| Module | [03 Device management](README.md) |
| Status | Approved (as built) |
| Implementation status | Verified (tests run 2026-12-11, section 7) |
| Owner | Device management (token rules reviewed by security separately) |
| Created / Updated | 2026-12-11 / 2026-12-29 |
| Version | 1.1 |
| Related Documents | [managed_cloud_server.md](managed_cloud_server.md), [device_registration.md](device_registration.md), [remote_access_switches.md](remote_access_switches.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/devices/enrollment.py`, `src/pai/security/tokens/device_scope.py`, `src/pai/api/middleware/auth.py`, `POST /devices/enroll` and `/devices/token/refresh` in `src/pai/api/routes/devices.py`, `APIClient._device_login` in `device/src/pai_device/transport.py`, table `DeviceEnrollmentModel` |

## 2. Problem Statement

A PAI-managed container must sign in as a device without holding the owner's password, and a leaked container credential must
not be able to act as the user (chat, confirm tasks, change switches, open terminals).

## 3. Goals and Non-Goals

### Goals
- Single-use, short-lived bootstrap secret; only its hash stored.
- A device-scoped JWT that every login-only route and WebSocket refuses.
- A fixed allow-list of routes the credential may call, bound to its own device id.

### Non-Goals
- Login of human accounts and JWT secret management (security module).
- Hardware attestation.

## 4. Current Implementation

### 4.1 Enrollment secret

- `mint_enrollment(session, user_id, device_id)`: spends every unused earlier secret of that device, creates `pai_enr_<token_urlsafe(32)>`, stores `sha256(secret)` with `expires_at = now + 15 min` (`ENROLLMENT_TTL`).
- `redeem_enrollment`: one conditional `UPDATE ... WHERE hash=? AND used_at IS NULL AND expires_at > now`; `rowcount != 1` means unknown, expired or used, so two concurrent redemptions cannot both win. Returns `(user_id, device_id)`.
- `revoke_enrollments(device_id)`: called when the device's WebSocket connects (managed server `_await_online`) and on destroy.
- `POST /devices/enrollment-token {device_id?}` (since 1.1): the signed-in owner mints a secret for a machine they run themselves, for one of their devices or, without `device_id`, for a new one. Login token only (a device credential gets 401), someone else's device = 404, audited as `device_sign_in_code_issued` without the secret. The answer is the only place the secret appears. Web page Settings > Devices: "Get a sign-in code", and "Sign-in code" on each computer or server.
- `POST /devices/enroll {enroll_token}` is public; any failure is the same 401 "Invalid or expired enrollment token".

### 4.2 Device token

- `create_device_token`: HS256 JWT signed with the login secret (`_auth._signing_secret()`), claims `sub` (user), `dev` (device id), `typ="device"`, 7 days (`DEVICE_TOKEN_TTL`).
- `decode_access_token` returns `None` for it, so chat, tasks, confirmations, agents, voice, terminal and admin refuse it. `decode_device_token` is only used by `AuthMiddleware` and the device WebSocket.
- `AuthMiddleware` accepts it only if `device_path_allowed(method, path, dev)` matches the `_ALLOWED` list: register, token/refresh, `{dev}/heartbeat`, `{dev}/crash-report`, `GET {dev}/remote-access`, `GET /account/devices`, plugin catalog/updates/artifacts/manifest/operations reads, `report-install|uninstall`, `plugins/device/{dev}/(reconcile|permissions|installed|<plugin>/config)`, and the transfer endpoints. Otherwise 403 `device_scope`. `request.state.device_scope` is set; `get_source_device_id` returns the token's device, not the header.
- Routes taking a device id in the body call `enforce_device_scope` (403 "bound to another device"); `/devices/register` checks `payload.device_id == scope`.
- `POST /devices/token/refresh` (device token only) returns a new 7-day token for the same device.
- The device WebSocket accepts a device token only when its `dev` equals the path id.

### 4.3 Device side (`APIClient`)

`device_mode` is on when there is an enrollment token or a saved device token, also when an e-mail and password are set (since 1.1; an expired saved token does not count while there is a password). `_device_login`: try `POST /devices/token/refresh` with the saved token (`<state_dir>/device_token`, written 0600 through a temp file and rename) if it is not expired; else `POST /devices/enroll` with `PAI_ENROLL_TOKEN`. Transient errors (network, 5xx, 429) retry (default 30 times, 2 s); other 4xx moves to the next credential. After success the enrollment token is dropped from memory. `ensure_token` renews a device token when less than one day is left. With neither a valid saved token nor an enrollment token: "No usable credential ... Get a new sign-in code on the web page Settings > Devices".

## 5. Known Limitations

- A device offline for more than 7 days, with the enrollment secret long spent, cannot sign in again until the owner restarts the server from the app (managed case) or re-enrolls. Intended, but there is no revocation list: a stolen device token is valid until expiry (7 days) unless the device is deleted (then its routes find no device) or the JWT secret rotates.
- `GET /updates/manifest` is not on the allow-list, so a device-credential agent always gets 403 from the backend relay and falls back to GitHub ([device_updates.md](device_updates.md)).
- The device token shares the login signing secret and algorithm and differs only by `typ`; the separation relies on `decode_access_token` rejecting `typ=device` (covered by test).

- The app's "Add a device" screen does not show the code yet; the web page does (ISS-0377).

## 6. Implementation Tasks / Acceptance (for follow-up)

- Decide whether `/updates/manifest` should be on the device allow-list (then add a test in `tests/security/test_device_enrollment.py`).
- Consider a per-device token revocation marker.

## 7. Implementation Status and Verification

Verified. `tests/security/test_device_enrollment.py` (single use and garbage rejected, newer secret revokes older, device token works on its routes only, cannot register another device, refresh rotates and a login token cannot refresh, device WebSocket only for its own device, catalog read allowed but nothing else under `/plugins`) and `device/tests/test_device_credential_signin.py` pass: 109 passed (`tests/devices tests/managed_servers tests/security/test_device_enrollment.py`) and 489 passed, 1 skipped (`device/tests`), 2026-12-11.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-29 | 1.1 | Sign-in codes for self-run devices; a device credential wins over a password. Checked with a real `pai-device` against a test server, with a wrong password also set: first start with the code, restart with the spent code, restart without it | ISS-0377 |
