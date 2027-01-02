# PAI Dev: the desktop app built from the checkout

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-016 |
| Title | PAI Dev: a second Linux desktop app, rebuilt from the local checkout, beside the released one |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2027-01-02 |
| Last Updated | 2027-01-02 |
| Version | 1.0 |
| Related Documents | [PAI-FE-011 two looks](ui_redesign.md), [PAI-FE-005 testing and goldens](testing_and_goldens.md), [PAI-FE-001 app architecture](app_architecture.md) |
| Related ADRs | none |
| Implementation References | `scripts/pai_dev_desktop.sh`, `frontend/linux/runner/my_application.cc` (`application_id`, `window_title`), `scripts/make_quiet_look_gif.py`, `assets/quiet_look.gif`, `assets/screens/` |

## 2. Problem Statement

The installed Linux desktop app is managed by `pai-desktop-update` and only changes when an app release is published
on its channel. While working on the frontend the owner wants a desktop app that follows the code in the checkout, without
giving up the released one. Running a second copy naively fails: the runner is a single-instance `GtkApplication` with a
fixed id, so a second start only focuses the first window, and the app keeps its device id and login under that id, so
two copies would share one device id and close each other's connection (ISS-0506).

The README also showed four admin-panel screenshots and no picture of the apps themselves.

## 3. Goals and Non-Goals

### Goals
- A menu entry "PAI Dev" that starts the app built from the checkout, rebuilding first only when frontend sources changed.
- It runs next to the released app: own window, own sign-in, own device id; the released app and its updater untouched.
- A running copy is never overwritten by a later build.
- The README shows the desktop app, the mobile app, the web app and the admin panel in one GIF that can be rebuilt.

### Non-Goals
- Hot reload (use `flutter run` for that); Android or other platforms; changing the backend.
- Publishing dev builds through the update channels.

## 4. Current Implementation

`pai-desktop-update` (`device/src/pai_update/desktop.py`) installs signed bundles into `~/.local/share/pai-app` and
starts `pai_mobile` from `app/current`. The runner set `application-id` and the program name to the compile-time
`APPLICATION_ID` (`com.example.pai_mobile`). `path_provider_linux` (and so `shared_preferences`) keeps data in
`~/.local/share/<application id>`, read from the running `GApplication`.

## 5. Proposed Design

### Runtime application id (`my_application.cc`)
`application_id()` returns `PAI_APPLICATION_ID` when set and valid (`g_application_id_is_valid`), else `APPLICATION_ID`.
It is used for `g_set_prgname` (window class, dock matching) and the `GtkApplication` id. Because the data folder follows
the running application's id, a copy with its own id gets its own storage without any Dart change. The window title is
"PAI (dev)" under a different id. With the variable unset nothing changes.

### Launcher (`scripts/pai_dev_desktop.sh`)
- `install` writes `~/.local/share/applications/pai-dev.desktop` (`StartupWMClass` = the dev id) and builds once.
- `launch` (the menu entry) takes a lock, computes a stamp (sha256 of the contents of `lib`, `linux` minus
  `linux/flutter/ephemeral`, `assets`, `pubspec.*`, plus the backend address and build mode; contents, not times, because a
  build rewrites the ephemeral folder), rebuilds with `flutter build linux --release --dart-define=API_BASE_URL=...` when
  it differs, then starts the bundle with `PAI_APPLICATION_ID=com.example.pai_mobile.dev`.
- Builds are copied to `~/.local/share/pai-dev-app/slots/<stamp>` and switched with one symlink (`current`); the current
  and previous slots are kept, so a running copy's files are never rewritten. A failed build keeps starting the last good
  one; the log is `last-build.log`; started from the menu it reports through `notify-send`.
- Backend: `PAI_DEV_API_BASE_URL` (the default in the script) as the build-time address; an address saved in the app wins,
  as in every build. `build` forces a rebuild, `uninstall` removes the entry and the slots (the app's data is kept).

### README tour (`scripts/make_quiet_look_gif.py`)
Frames with a caption bar: desktop screens from the quiet-look goldens (`quiet_<screen>_desktop_dark.png`), phone screens
three per frame (`quiet_<screen>_phone_dark.png`), then every `assets/screens/web_*.png` and `admin_*.png`. ffmpeg encodes
one palette GIF (`assets/quiet_look.gif`). Goldens keep the app frames current without a running stack.

### Security and Reliability
- The id comes only from the local environment of the user who starts the app; an invalid id falls back to the default.
- The dev copy is a separate device to the backend (its own enrolment/login), never a second holder of the released app's
  device id.
- Screenshots in `assets/screens/` are published with the repository: they must not show a real account's data
  (an admin panel shows every account, so take them from a demo backend).

## 6. Design Alternatives

- **A second CMake `APPLICATION_ID` for dev builds**: the CMake cache is configured once per build folder, so the id
  could leak into a release build made from the same folder; a runtime id cannot.
- **`flutter run` from a terminal**: already possible, but not a menu app, and it shares the released app's id.
- **A dev update channel built on every commit**: needs CI and signing for each change; the checkout is the source here.

## 7. Implementation Plan

1. Runtime id and title in the runner. 2. Launcher script with stamp, slots and menu entry. 3. GIF script, README.

## 8. Implementation Status

Implemented. Built and started on Linux (separate data folder `com.example.pai_mobile.dev` confirmed; the stamp is
unchanged after a build). The GIF has all four parts. The web and admin frames come from a throwaway backend
(this checkout, an empty SQLite database, a demo admin, three made-up devices, requests through the live-test
AIRouter key) captured with headless Chrome on 2027-01-02, so they hold no real account's data.

## 9. Testing and Validation

- Manual: `scripts/pai_dev_desktop.sh install`, start from the menu next to the released app, check both windows run and
  the dev one shows "PAI (dev)" and asks for its own sign-in; change a Dart file and start again (rebuild), start again
  (no rebuild).
- `.venv/bin/python scripts/make_quiet_look_gif.py` regenerates the GIF; `flutter test test/ui` keeps the goldens it uses.

## 10. Known Limitations and Future Work

- Screenshots are taken by hand (headless Chrome against a throwaway demo backend); they do not follow the code like
  the goldens do. The Graph frame already shows the top-down layout of PAI-API-010 (PR #732). Replace `web_*.png` / `admin_*.png` (1280x800) and rebuild the GIF.
- A release build takes about a minute when sources changed; Linux only.

## 11. Change History

| Date | Version | Change |
|---|---|---|
| 2027-01-02 | 1.0 | First version: runtime app id, PAI Dev launcher, README tour GIF. |

## 12. References

- `device/src/pai_update/desktop.py` (the released app's launcher), ISS-0506 (two copies sharing a device id).
