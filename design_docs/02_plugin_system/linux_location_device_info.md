# Linux location and device info plugins

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-PLG-018 |
| Title | `location.get` and `device.info` on the Linux desktop (native plugins, same contract as Android) |
| Module | [02 Plugin system](README.md) |
| Status | Implemented |
| Owner | Chethan |
| Created | 2026-12-17 |
| Last Updated | 2026-12-30 |
| Version | 1.1 |
| Related Documents | [plugin catalogue](plugin_catalogue.md), [native C ABI v2](native_abi_v2.md), [manifest and schema](manifest_and_schema.md), [plugin versioning](plugin_versioning_and_release.md), [computer control](computer_control_plugin.md) (the other portal client) |
| Related ADRs | none |
| Implementation References | `plugin_registry/plugins/location/1.0.4/linux/src/location_plugin.cpp`, `plugin_registry/plugins/device_info/1.0.3/linux/src/device_info_plugin.cpp`, `plugin_registry/shared/pai_portal.{h,cpp}` (`pai::portal::Location`), `plugin_registry/shared/testing/mock_portal.cpp` (Location interface), `plugin_registry/contracts/location.json`, `plugin_registry/contracts/device.json` |

## 2. Problem Statement

`location.get` ("where am I?") and `device.info` (battery, network, storage, system) existed only for Android phones.
A goal sent from the Linux desktop app, or one the router sent to the desktop, had no device that offered them, so the
planner either asked for a phone or could not plan at all (ISS-0385).

## 3. Goals and Non-Goals

Goals:
- The same two capability ids on Linux desktops, with the parameters and result fields of the Android plugins, so one
  plan works on either device (shared contract, PAI-ORCH-034 section 4.7).
- Location through the desktop's own consent: the XDG Location portal (GeoClue behind it), never a direct GeoClue or
  IP-geolocation call, and still "ask first" in PAI (`requireConfirmation: true`, medium risk), like Android.
- `device.info` needs no permission and no confirmation, reads only `/proc`, `/sys`, `/etc` and `statvfs`, and never
  runs a program.

Non-goals: continuous tracking (one fix per call), Wi-Fi network names or MAC addresses, X11 without a portal.

## 4. Current Implementation

**`location` 1.0.4 linux** (`libpai_location.so`, native module `pai.location`, gio):
- `pai::portal::Location(accuracy, timeout_ms)` in the shared portal client: `CreateSession` (accuracy 5 for
  `precision: high`, 4 otherwise), subscribe to `LocationUpdated` filtered on that session BEFORE `Start` (the fix may
  come before the request's answer), wait for the first fix, a refusal (code 1) or the time limit, and always
  `Session.Close`.
- Errors: `portal_unavailable` (no Location interface), `permission_denied` (refused in the desktop dialog or location
  services off), `no_fix`, `timeout`, `bad_parameter`; each with a plain `message` and a `hint`.
- `precision: last_known` returns the fix of an earlier call in the same process (`provider: last_known`, `age_ms`) and
  otherwise asks the portal. `timeout_ms` defaults to 10 000, clamped to 1 000..30 000.
- Result: `ok`, `latitude`, `longitude`, `accuracy_m`, `provider` (`geoclue`), `time_ms`, `age_ms`, plus
  `altitude_m` (only when known) and the portal's `description` (cut at 200 characters).

**`device_info` 1.0.3 linux** (`libpai_device_info.so`, native module `pai.device`, no gio):
- `system`: DMI vendor/model, `PRETTY_NAME`, kernel, arch, hostname, locale, time zone, uptime, CPU model and cores,
  memory, desktop and session type. `battery`: the first `Battery` under `/sys/class/power_supply` that is not a
  peripheral's (`scope=Device`), mains/USB plugged state, `count` when more than one. `network`: the default-route
  interface, its `operstate`, kind (wifi / cellular / vpn / ethernet) and IPv4 addresses. `storage`: `/` and, when on
  another disk, the home folder.
- `sections` picks parts; an unknown name is `bad_parameter`. `PAI_DEVICE_INFO_ROOT` prefixes every file it reads, for
  tests only (addresses are then not read).

**Android manifest-only versions** (`location` 1.0.4 android, `device_info` 1.0.3 android): the same dex, with `error`
and `message` declared in the output schema (the code always returned them), so both platforms meet the new contracts.

### Android: the phone's Location switch (ISS-0475)
Android has two separate things: the location *permission* (may PAI use the position) and the Location *switch* (does the
phone find one at all). Granting the first never offers the second. `LocationSwitch.kt` (app, not the plugin: only an
activity may show the box) offers it:

- **Installing or enabling** a plugin with the `location` permission: `PluginService` calls `turnOnLocation` after it loaded.
  Not when plugins are restored at start, and never awaited: the plugin is installed whatever the answer.
- **A request** (`PluginManager.invoke`): before the plugin runs, waiting at most 20 s for the answer (the capability's limit
  is 40 s). After a "no" the plugin runs and answers `location_off` as before, and requests do not ask again for a minute.
- With PAI on the screen it is the system's own box (Play services `SettingsClient`); a phone without Play services gets the
  Location page of the settings. In the background Android allows no box: a notification opens that page instead.

An app cannot turn Location on by itself; the user always decides.

## 5. Proposed Design

As implemented (section 4).

## 6. Design Alternatives

- GeoClue's own D-Bus API: works without a portal but bypasses the desktop's per-app consent; the portal is what
  sandboxed and unsandboxed apps are expected to use.
- IP geolocation from the backend: city-level at best, sends the address to a third party, and is not the device's
  position.
- Running `upower`, `nmcli`, `lsblk` for device info: needs those programs and parsing their text; the kernel files
  give the same facts.

## 7. Implementation Plan

Done in one change (see section 11).

## 8. Implementation Status

Implemented: both libraries built and committed, manifests validated, contracts written, tests pass. Not yet run from
the Linux app on a live stack (install + enable per device).

## 9. Testing and Validation

- `plugin_registry/tests/plugins/location/test_location_linux_native.py`: the library against the mock portal on a
  private D-Bus: a fix (with and without altitude), accuracy per `precision`, a fix before the answer, refusal,
  no fix, no portal, bad precision, `last_known` with and without an earlier fix, `Session.Close`; every result is
  checked against the `outputSchema`.
- `plugin_registry/tests/plugins/device_info/test_device_info_linux_native.py`: fake system trees (a laptop on Wi-Fi
  with a charging battery and a mouse battery, no battery and no route, a tunnel that is down, two batteries), section
  filtering, bad sections, and one call on the real machine; schema-checked.
- `plugin_registry/tests/registry/test_registry_shared_contracts.py` with the new contracts.
- Run: `.venv/bin/python -m pytest plugin_registry/tests/plugins/location plugin_registry/tests/plugins/device_info -q`.

## 10. Known Limitations and Future Work

- Location needs `xdg-desktop-portal` with a Location backend (GNOME's has one; location services must be on). KDE
  and other desktops without it answer `portal_unavailable` with a hint.
- `last_known` is kept only while the plugin process lives (no fix is written to disk).
- `network.metered` and the Android `system.android`/`sdk` fields are not filled on Linux (optional in the contract).
- Android: the box itself needs a real phone; the tests cover when it is asked and that the app offers it, not the system's box.

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2026-12-17 | 1.0 | Linux `location` 1.0.4 and `device_info` 1.0.3, Android manifest-only versions, contracts `location` and `device`, Location interface in the shared portal client and the mock portal (ISS-0385). |
| 2026-12-30 | 1.1 | Android: offer to turn the phone's Location on, at install and when a request needs it (ISS-0475). |

## 12. References

- XDG Desktop Portal, `org.freedesktop.portal.Location`.
- Linux kernel `power_supply` class (`Documentation/ABI/testing/sysfs-class-power`).
