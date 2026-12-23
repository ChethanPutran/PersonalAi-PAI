# Device Crash Reports

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-009 |
| Title | Redacted crash reports from device agents |
| Module | [03 Device management](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented (storage, bounds, upload Verified; redaction Verified WEAK for env-style and URL secrets) |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [device_agent_package.md](device_agent_package.md), [device_enrollment_and_credentials.md](device_enrollment_and_credentials.md), [device_updates.md](device_updates.md) |
| Related ADRs | none yet |
| Implementation References | `device/src/pai_device/crash.py` (`record`, `upload_pending`, `redact`), `src/pai/devices/crash_reports.py` (`CrashReportStore`, `redact`, `clean_report`), routes `POST|GET|DELETE /devices/{id}/crash-report(s)`, call sites `_entry._run_once`, `DeviceAgent._upload_crash_reports` |

## 2. Problem Statement

After an update an agent can crash on a machine nobody is watching. The owner needs the cause, but a traceback can hold
home paths, user names, tokens and e-mails.

## 3. Goals and Non-Goals

### Goals
- Save a redacted traceback when the agent dies; upload it after the next successful start.
- Redact on the device and again on the server; bound size and count; owner-only reads.

### Non-Goals
- Telemetry of any kind, crash reports of the backend, symbolication.

## 4. Current Implementation

- **Device**: `_entry._run_once` catches an exception out of `DeviceAgent.run`, calls `crash.record(state_dir, exc)` (never raises) and re-raises. The report has `kind`, `summary` (300 chars), `version` (`pai-device`), `python`, `platform`, `occurred_at`, `traceback` (24 000 chars, keeping the end). Stored under `<state_dir>/crash/<ms>.json`, mode 0600, newest 5 kept.
- **Upload**: a background task at agent start calls `upload_pending`: for each file `POST /devices/{id}/crash-report`; success deletes it, a failure stops the loop and retries at the next start. Unreadable files are deleted.
- **Server**: `CrashReportStore` writes JSON files (no DB table) under a directory keyed by `sha256(user_id, device_id)[:32]` (dir 0700, files 0600); `clean_report` keeps only known fields, redacts again and bounds them; max 20 reports per device, 30 days. The device may post only about itself (`enforce_device_scope` plus the device-token allow-list entry `POST {dev}/crash-report`); `GET` and `DELETE /devices/{id}/crash-reports` are owner-only (someone else's device = 404), a device credential cannot call them.
- **Redaction** (identical regexes in both places): home directories to `~`, JWTs and `pai_enr_` secrets to `[token]`, `Bearer|Basic x`, `password|secret|token|api_key|authorization = value`, e-mail addresses.

## 5. Known Limitations

- Two copies of the redaction code (`crash.py` and `crash_reports.py`) must be kept in step by hand; no test compares the two implementations with each other.
- The crash recorder only sees exceptions that escape `DeviceAgent.run`; a hard kill (SIGKILL, OOM) or a crash inside a plugin's native library leaves nothing.
- Only the agent's own process: the CLI and plugin subprocesses are not covered.
- The store is files on one backend node (not shared across instances).
- Redaction is pattern-based: secrets without one of the recognized shapes survive.

## 6. Implementation Tasks / Acceptance (for follow-up)

- Share one `redact` implementation through `pai_update` or a tiny shared module imported by both sides (keeps the no-import rule).

## 7. Implementation Status and Verification

Verified. `tests/devices/test_crash_reports.py` (redaction, field bounding, per-user store, expiry and cap, damaged file, device-credential permissions) is inside the 109-pass run; `device/tests/test_device_crash_reports.py` is inside the 489-pass run (2026-12-11).

## Deep audit 2026-12-11

The device-side `crash.redact` was run against 20 strings ([device_agent_deep_audit.md](device_agent_deep_audit.md) row 28). It redacts home paths, JWTs, `pai_enr_` tokens, `bearer`, `password=x`, `api_key: x` and e-mail addresses. It does NOT redact `PAI_PASSWORD=x`, `DATABASE__PASSWORD=x`, `SECURITY__JWT_SECRET=x`, `OPENAI_API_KEY=sk-...` (the `\b` anchor sits inside the name), URL credentials (`https://user:pw@host`), quoted-key dicts (`{'password': 'x'}`), pydantic `input_value='x'`, AWS or GitHub tokens and private-key headers. Files are 0600 and 5 are kept (ran: 10 written, 5 kept). A config validation error that echoes `PAI_PASSWORD=...` would be stored and uploaded unredacted by the device; the server-side redaction (`pai/devices/crash_reports.py`) has the same pattern family and was not re-run in this pass.

## 8. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-22 | 1.1 | A report file is named `<ms><seq>.json`, the first free name | Two crashes in the same millisecond overwrote each other (ISS-0403) |
| 2026-12-22 | 1.2 | Redaction (device and server copies) covers `NAME_PASSWORD=`, `*_API_KEY=`, URL credentials, quoted dict keys, AWS/GitHub/Slack/Google/sk- key shapes | ISS-0164 |
| 2026-12-23 | 1.3 | Redaction time grows with the length, not its square (device and server copies) | ISS-0409 |
