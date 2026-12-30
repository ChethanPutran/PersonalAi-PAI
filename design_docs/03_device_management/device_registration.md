# Device Registration

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-002 |
| Title | Device registration, identity and ownership |
| Module | [03 Device management](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-29 |
| Version | 1.2 |
| Related Documents | [device_architecture.md](device_architecture.md), [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md), [device_agent_package.md](device_agent_package.md) |
| Related ADRs | none yet |
| Implementation References | `DeviceManager.register`, `_find_stale_twin`, `_register_new_device`, `rename`, `refresh_metadata`, `assign_user`, `unregister` in `src/pai/devices/manager.py`; `POST /devices/register` in `src/pai/api/routes/devices.py`; agent side `DeviceAgent._register` in `device/src/pai_device/agent/agent.py` |

## 2. Problem Statement

An app or agent restarts, is reinstalled, or is signed into by a different account, and must keep a stable device identity
(so plugin assignments and switches stay), without ever receiving another user's device.

## 3. Goals and Non-Goals

### Goals
- The backend owns id generation; a client may send back an id it stored.
- Re-registering updates metadata in place.
- A device id belonging to another account is never reused.
- A reinstall (id lost) does not leave a duplicate record.

### Non-Goals
- Proving the machine is who it says (registration is by an authenticated user or a device credential, not hardware attestation).
- Credentials: [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md).

## 4. Current Implementation

### 4.1 Request

`POST /devices/register` with `DeviceRegistration {device: DeviceRegistrationInfo, device_id?, connection_type?, connection_config?}`.
`DeviceRegistrationInfo` = name, `device_type` (`server|desktop|mobile|...`), app/runtime/platform/os versions, `architecture`, `hostname`, `capabilities`, `metadata`.
Caller is a login token, or a device token whose bound device equals `payload.device_id` (else 403 "bound to another device").
Response `DeviceRegistrationResponse {success, device_id, device, message}`. Any unexpected error is a 500 "Failed to register device".

### 4.2 Algorithm (`DeviceManager.register`)

1. **Foreign id.** If the id exists in the registry and belongs to a different user, log a warning and drop the id (a new record is minted for this user).
2. **Reinstall twin.** If no id: among the user's devices that are not ONLINE, match on `(name, platform, device_type, architecture, hostname)`. A renamed device (`name_locked`) matches without its name when `platform_version` (the exact system build) is equal too (ISS-0497). Exactly one match reuses its id; zero or several does not merge (two phones may share a generic hostname).
3. **Known in memory.** `refresh_metadata` (merge, persist, event `DEVICE_METADATA_REFRESHED`), registry heartbeat, status ONLINE. Returns the existing record.
4. **Known id, not in memory.** Restore with the caller's id (`_register_new_device`).
5. **New.** `uuid4()` id, status ONLINE, `last_seen` now; persist first (a DB failure is logged and traced, the registry copy is still created), mirror in registry, publish `DEVICE_REGISTERED`, invalidate the router; then `assign_user`.

Registering marks the device ONLINE even though no WebSocket exists yet; real connectivity comes from `attach_connection` ([device_architecture.md](device_architecture.md)). Managed servers set the device OFFLINE after pre-creating it for that reason.

### 4.3 Names and metadata

- `PATCH /devices/{id}` renames (1 to 80 chars, whitespace collapsed) and sets `metadata.name_locked`, after which `refresh_metadata` drops the `name` the app re-sends on each launch. Both places that load a device from the database read the saved metadata, so the lock survives a backend restart.
- `refresh_metadata` never changes the owner; `assign_user` does, deliberately, in DB then registry.
- `DELETE /devices/{id}`: if the device belongs to a managed cloud server the whole server is destroyed; otherwise `unregister` (disconnect, DB delete, registry delete, event, router invalidation).

### 4.4 Agent side

`DeviceAgent._register`: id source is the device-credential's bound id, else `<state_dir>/device_id`, else none. Up to 5 attempts, delays `min(60, 2**attempt)` s. On success the id is written back to `device_id` and set as `X-PAI-Device-Id` on every later call (`APIClient.device_id`). Failure after 5 tries raises `RuntimeError("Could not register with backend")` and the agent exits (via the crash recorder, see [crash_reports.md](crash_reports.md)).

## 5. Known Limitations

- Identity is by shared state files and by the heuristic twin match; a cloned `device_id` file on two machines makes them one device (they will fight over the connection: the newest WebSocket replaces the older).
- A renamed device whose system was updated between uninstall and reinstall is not recognised and gets a new record; so is a record that is still ONLINE when the reinstalled app signs in. Two identical phones with the same build cannot be told apart.
- The twin heuristic is by name, so two offline devices with the same name and hostname are never merged and one reinstall adds a record.
- Registry restore after a restart relies on the DB row; list calls reload from DB when a user's registry slice is empty (`list_devices`), which is a drift workaround, not a proof of consistency. That reload only adds devices the registry lacks; it never changes who is online (ISS-0408).
- Inconsistent ownership errors: `disconnect` and `DELETE` answer 403 "Not your device" and `invoke` 403 "Device belongs to a different user", while `remote-access`, `rename`, `heartbeat` and `trust` answer 404. This leaks that the id exists, contrary to the "someone else's device = not found" rule stated in CLAUDE.md for remote access.

## 6. Implementation Tasks / Acceptance (for follow-up)

- Make every owner check use the same 404 helper (`_owned_device`).
- Add a test for the foreign-id branch over HTTP (the manager branch is covered).

## 7. Implementation Status and Verification

Implemented. `tests/devices/test_reinstall_dedupe.py` (offline twin reused, online twin not merged, other user's id never reused, restore keeps caller's id) and `device/tests/test_device_credential_signin.py` pass (2026-12-11, 109 and 489 tests respectively).

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-23 | 1.1 | The list reload no longer puts other devices offline | ISS-0408 |
| 2026-12-29 | 1.2 | A chosen device name survives a backend restart: `_load_from_db` and `_resolve_device_or_reload` load `metadata_json` (`name_locked`) | ISS-0455 |
| 2026-12-30 | 1.3 | A reinstalled app finds its record although the user renamed the device | ISS-0497 |
