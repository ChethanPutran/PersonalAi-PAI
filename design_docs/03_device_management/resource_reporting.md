# Device Resource Reporting

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-DEV-021 |
| Title | Resource figures devices report to PAI (CPU, memory, GPU, network, battery, PAI's own use) |
| Module | [03 Device management](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented for Linux/desktop/server agents (tests); Linux desktop app implemented (tests); Android code written, Dart side tested, Kotlin NOT compiled or run on a device; routing does not use the figures yet |
| Owner | Device management |
| Created / Updated | 2026-12-11 / 2026-12-30 |
| Version | 1.5 |
| Related Documents | [presence_history.md](presence_history.md), [remote_access_switches.md](remote_access_switches.md), [device_architecture.md](device_architecture.md) |
| Related ADRs | none yet |
| Implementation References | `src/pai/devices/resources.py` (`sanitize_sample`, `sanitize_profile`, `DeviceResourceService`), `storage/models.py` (`DeviceResourceSampleModel`, `DeviceModel.allow_resource_reporting`, `resource_profile`), `storage/repositories/device.py` (`upsert_resource_bucket`, `prune_resource_samples`), `api/routes/devices.py` (`_ingest_resources`, `/devices/{id}/resource-reporting`), `api/routes/system.py` (`/system/devices/{id}`, `/resources`), `config/models/devices.py`; device: `device/src/pai_device/resources.py`, `agent/agent.py` (`_resource_extra`); app: `frontend/lib/device/resource_reporter.dart`, `linux_resource_probe.dart`, `resource_sharing.dart`, `android/.../resources/ResourceProbe.kt`; admin: `static/js/device_resources.js`, `views/devices.js` |

## 2. Problem Statement

PAI knew only whether a device was online. To analyse load, and later to route a request to the device with the most headroom,
the backend needs the device's own view of its CPU, memory, GPU, network and battery, and how much of it PAI itself uses.

## 3. Goals and Non-Goals

Goals: every platform reports the same layout on its heartbeat; the owner can switch it off per device; history is kept for a
configurable time (default 10 days); the admin sees live figures and history in the device dialog.
Non-goals (this version): routing on the figures (a later step, ranking only among targets that already qualify, behind a
config flag and first in a shadow mode), alerts, per-process detail, per-user charts.

## 4. Current Implementation

**Wire contract (v1).** The existing heartbeat (WS `heartbeat` frame, or `POST /devices/{id}/heartbeat` body when the socket is
down) gains optional `resources` (every beat) and `profile` (first beat after connect, then every 30th). Unknown is `null`,
never 0. `resources`: `cpu{percent,load1,cores}`, `memory{total,available}`, `disk{total,free}`, `gpus[{name,util,mem_total,
mem_used}]`, `network{kind,metered,rx_bps,tx_bps,rtt_ms}`, `battery{percent,charging,power_save}|null`, `thermal`, `pai{cpu_percent,
rss,tasks_running,tasks_max}`. `profile`: `cpu_model, cores, ram_total, disk_total, gpus, has_battery, os`. Only aggregates leave
the device: no process names, paths or command lines.

**Switch.** `allow_resource_reporting`, **on by default** (column default 1, so existing devices start sharing), owner only
(`GET|PUT /devices/{id}/resource-reporting`, audited as `device_resource_reporting_changed`), carried in the `connected` frame
and pushed as `device.switches`. Enforced on the SERVER too: figures from a device whose switch is off are dropped. Turning it off
also deletes the stored buckets and the stored profile. It is advisory data: nothing here authorizes anything.

**Server.** `sanitize_sample` validates and clamps every number (non-finite, out of range, wrong type = `None`; unknown network
kinds and thermal names = unknown; at most 16 GPUs; an unknown schema version is ignored). `DeviceResourceService` keeps the
newest sample per device in memory (`latest()` marks it `stale` after 90 s, to be treated as unknown), averages samples into
buckets of `devices.resource_bucket_seconds` (default 300) and writes ONE row per bucket (`device_resource_samples`: avg/max of
CPU, memory %, GPU, network, rtt, PAI CPU/RSS; battery min/last, charging, peak tasks). Raw 20-second samples are never stored.
A restart mid-bucket merges into the stored row (sample-weighted). A maintenance task flushes buckets of devices that went quiet and
deletes rows older than `devices.resource_retention_days` (**default 10**, editable in config / admin Settings, restart to apply).
Deleting a device deletes its rows.

**Device agent (`pai-device`).** `ResourceCollector` uses `psutil` (a new dependency, optional at run time: without it nothing is
reported): non-blocking CPU, memory, disk of the state directory, network rates between beats, battery, PAI's own CPU/RSS
including plugin subprocesses, tasks in flight; GPUs through `nvidia-smi` (3 s limit; absent or failing is remembered and retried
every 10 minutes); `rtt_ms` is the heartbeat to ack time. Measuring runs in a thread and can never break the heartbeat.

**Android (Flutter app).** `ResourceProbe.kt` (MethodChannel `pai/resources`) reports memory, disk, battery, power saver, thermal
status, network kind/metered/rates and the app's own CPU/memory. Machine-wide CPU is not readable by apps on modern Android, so
`cpu.percent` is `null` there (the app's own figure is `pai.cpu_percent`). The Dart `ResourceReporter` adds the figures to the
heartbeat while the switch is on; Profile has a "Share resource usage" switch.

**Linux desktop (Flutter app, v1.5).** `LinuxResourceProbe` (`frontend/lib/device/linux_resource_probe.dart`) gives the same
figures as `pai-device`, read from `/proc` and `/sys` without a new dependency: CPU and load, memory, the disk that holds the home
folder (`df`), network rates of the interface with the default route only (VPN and container interfaces would count traffic twice),
the machine's battery (a mouse's is skipped), NVIDIA GPUs (`nvidia-smi`, 3 s limit, asked again after 10 minutes when absent) and
the app's own CPU and memory. CPU and network rates need two samples, so the first beat has `null` there. Before 1.5 the desktop
app sent no figures at all (ISS-0473).

**Admin rows (v1.5).** On the quiet device page and column, CPU, memory, disk, each GPU and the battery are meters
(`resourceBars`); network, temperature and PAI's own use are labelled rows (`figureRows`). A figure that is missing keeps its row
with the reason (Android does not let apps read the whole device's CPU use; this device has no battery; not reported).

**Admin.** `GET /system/devices/{id}` adds the latest sample, the profile and the switch; `GET /system/devices/{id}/resources?range=

**Admin live view (v1.4).** While a device is open on the admin Devices page (the column beside the list or the device's own
page in the quiet look, the dialog in the HUD), its figures follow the heartbeats (every 20 s from `pai-device`, 30 s from the
app). `DeviceResourceService.ingest` publishes the newest sample as `device.resources` (`EventType.DEVICE_RESOURCES`, data
`{device_id, latest}`: only the figures the device already reported) on the event bus, at most once per device every
`LIVE_MIN_INTERVAL_SECONDS` (10 s), and only for samples that were stored, so never while the owner's switch is off. Only the
admin SSE stream subscribes to `device.*` figures (`ADMIN_PATTERNS`); the session task stream, the per-user task log and the
notification feed listen to task/dag/connect events only, and the admin history skips it (`HISTORY_SKIP`, the buckets are the
stored record). Fallback: when no event came for 20 s the page asks `GET /system/devices/{id}/resources/latest` (admin only,
`{device_id, sharing, latest}`, no buckets; `latest` is `null` while sharing is off). The browser side is `js/device_live.js`
(`createLiveFeed`: bus listener, polling timer, `visibilitychange` pause, one `stop()` for all of it, called on another
device, on leaving the view and on closing the dialog) and `js/device_pane_model.js` (`appendLivePoint` puts the sample into the
newest stored bucket, weighted like the server's open bucket, or starts a new one; nothing is refetched and stored buckets keep
their 5-minute meaning). A "Live · updated HH:MM:SS" note sits beside the Resources heading; "Paused" while the tab is hidden.
Tests: `tests/admin/test_device_resources_live.py` (throttle, admin-only stream, no user stream, not in history, switch off,
latest route), `node --test tests/admin/js/device_live.test.mjs tests/admin/js/device_pane_model.test.mjs`.

**Owner.** `GET /devices/{id}/resources/latest` (`api/routes/devices.py`, `devices/resource_summary.py`, PAI-FE-008 T7) returns a short summary of one of YOUR devices for the app's Devices tab: `state` (`live` | `stale` | `unavailable` | `off`, a `StrEnum`), `cpu_percent`, `memory_used_pct`, `disk_used_pct`, `battery_percent`, `charging`, `network_kind`, `age_seconds`. Owner only (someone else's device is 404); the resource-reporting switch off gives `off` and no figures; no sample gives `unavailable`, an old one `stale`; unknown figures are `null`, never 0. Tests: `tests/devices/test_resource_summary.py`.
1h|24h|7d|10d` returns the stored points. The device dialog shows the latest figures, the hardware line and line charts
(CPU/memory/GPU, PAI's own CPU, battery, network), shrunk to at most 72 points in the browser.

## 5. Known Limitations

- Nothing routes on these figures yet; a shadow-mode scorer only records what it would pick ([PAI-ORCH-016](../01_orchestration/resource_aware_routing.md)). Planned: manifest hints, ranking after the hard checks, in-flight task counts kept on the
  server, a shadow mode that only logs the choice.
- The Kotlin probe was reviewed but not compiled or run on a device; no test drives the real heartbeat timer in the app.
- The macOS and Windows apps report no figures; the Linux app finds the network only through an IPv4 default route.
- Desktop agents report `network.kind: unknown` and `metered: null`; no thermal data; GPUs only for NVIDIA.
- The latest sample lives in memory: after a backend restart it is empty until the next heartbeat.
- The live view is per backend instance: with several instances behind a balancer the event travels over NATS only when it is
  configured, and the polling fallback reads the instance the browser reached.
- A 5-minute bucket cannot show spikes shorter than it except through its `max` columns.
- The owner's switch is in the app's Profile, the web Settings page ("Share resource usage" on each device card; turning it off asks first) and the REST API.
- Retention is one global value; there is no per-user override and no export.

## 6. Implementation Tasks / Acceptance (for follow-up)

Routing score with a config flag and shadow mode; compile and device-test the Android probe; macOS/Windows battery and metered
detection; optional export of the history.

## 7. Implementation Status and Verification

`.venv/bin/python -m pytest tests/devices device/tests/test_device_resource_reporting.py -q`; `node --test tests/admin/js/*.test.mjs`;
`flutter test test/device test/channels`. Backend and device tests cover validation, bucket averaging, restart merge, pruning,
the switch (including server-side enforcement and deletion), the admin endpoints and the heartbeat payload.

## 8. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-30 | 1.5 | The Linux desktop app reports its figures; every figure has its own labelled meter or row on the admin device page, a missing one says why (ISS-0473) |
| 2026-12-17 | 1.4 | Admin live view: throttled admin-only `device.resources` event, `GET /system/devices/{id}/resources/latest`, the quiet Devices column and device page from the AdminDevices / AdminDeviceDetail boards (ISS-0386) |
| 2026-12-13 | 1.3 | Added the owner-readable `GET /devices/{id}/resources/latest` (summary, switch honoured, stale and unavailable states) |
| 2026-12-11 | 1.0 | Created |
| 2026-12-11 | 1.2 | Web Settings page (`api/user/settings.html`) got the "Share resource usage" switch (`PUT /devices/{id}/resource-reporting`, confirm before turning off). Checked by rendering the page in headless Chrome against a mocked API |
| 2026-12-11 | 1.1 | Fix: `tests/devices/test_resources.py` shared its basename with `tests/leaks/test_resources.py`, so one pytest process over `tests` failed at collection (pytest has no `__init__.py` packages here). Renamed to `tests/devices/test_device_resources.py`. Rule: test file basenames must be unique across `tests/` and `device/tests/` |
