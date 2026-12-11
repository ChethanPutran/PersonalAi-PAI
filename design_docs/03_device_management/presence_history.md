# Device Presence History

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-020 |
| Title | Online/offline history of a device, for the admin panel and load analysis |
| Module | [03 Device management](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (tests: `tests/devices/test_presence_history.py`; admin UI not browser-tested) |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [device_architecture.md](device_architecture.md), [resource_reporting.md](resource_reporting.md) |
| Related ADRs | none yet |
| Implementation References | `storage/models.py` (`DevicePresenceEventModel`), `storage/repositories/device.py` (`_record_presence`, `presence_events`, `presence_before`), `devices/presence_history.py`, routes `GET /system/devices/{id}` and `GET /system/devices/{id}/history`, `api/admin/static/js/views/devices.js` |

## 2. Problem Statement

The device record only holds the CURRENT status and `last_seen`. Nobody could say when a device was up, how often it
dropped, or how its load pattern looked over a week.

## 3. Goals and Non-Goals

Goals: keep every online/offline transition; show owner and device details and a history in the admin Devices tab.
Non-goals: CPU/memory load samples (this is availability only), alerts, a per-user view of the history.

## 4. Current Implementation

- Table `device_presence_events` (append-only; `device_id`, `status` online|offline, `reason`, `at`; index on device + time;
  rows are removed with the device). Created by `create_all`, no column migration needed.
- `DeviceRepository` writes an event only when the stored status really changes, in `update_status` (reason `connected`,
  `disconnected`, or `heartbeat_timeout` from the stale-presence sweep), `mark_offline_except` at startup
  (`backend_restart`) and `upsert` (`registered`). Every status change in `DeviceManager` goes through these, so nothing
  else needs to know.
- `devices/presence_history.py` (pure) turns events into intervals, uptime %, connection counts, longest spans and online
  seconds per hour/day bucket. Time before the first recorded event is "not recorded", never guessed as offline.
- Admin only: `GET /system/devices/{id}` (owner, platform, versions, switches, plugins, capabilities) and
  `GET /system/devices/{id}/history?range=1h|24h|7d|30d|90d&bucket=hour|day`. The Devices tab opens both in a dialog.

## 5. Known Limitations

- Retention: `devices.presence_retention_days` (default 90, editable in config / admin Settings, restart to apply). `DeviceManager.prune_presence` runs at start and hourly and calls `DeviceRepository.prune_presence_events`, which deletes events older than the cutoff but **keeps the newest older event of each device** as an anchor, so a device that has been up for longer than the retention still reads as online instead of "not recorded". A history range longer than the retention shows less than asked.
- After a backend crash the offline event is stamped at the next start, not at the crash.
- Presence is recorded only when something calls the manager; a device with no connection that is read nowhere is
  expired lazily (`_expire_stale_presence`), so its offline event may be late.

## 6. Implementation Tasks / Acceptance (for follow-up)

Add a per-user history view if owners need it.

## 7. Implementation Status and Verification

`.venv/bin/python -m pytest tests/devices -q`: passed; `node --test tests/admin/js/*.test.mjs`: 134 passed.

## 8. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 1.0 | Created |
| 2026-12-11 | 1.1 | Added retention: `devices.presence_retention_days` (90), hourly pruning that keeps one anchor event per device. Tests in `tests/devices/test_presence_history.py` (anchor kept, recent untouched, manager uses the configured days) |
