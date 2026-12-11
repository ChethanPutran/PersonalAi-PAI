# 13 Frontend

| Field | Value |
|---|---|
| Document ID | PAI-FE-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 (source read at architecture level; `flutter test test/tasks test/terminal test/notes test/cloud_server test/plugins test/device`: 206 passed, 2 failed (golden pixel diffs); `flutter analyze`: 129 info, 0 errors/warnings) |

## Responsibilities

The Flutter app (Android and Linux desktop): signs in, registers the device and holds its WebSocket, runs plugin
capabilities the backend sends (through a native bridge), and shows chat, tasks, plugins, schedules, agents, notes,
documents, terminal, transfers, watches, cloud server and profile screens. It speaks only the backend's public REST,
SSE and WebSocket API. It does not decide routing or authorization (modules 01 and 08).

## Packages

| Path | Role |
|---|---|
| `frontend/lib/` | 25 feature folders (logic) + `ui/` (77 widget files), `app.dart` composition root |
| `frontend/android/` | Kotlin plugin host (`com.pai.agent.*`), JNI/C++ loader, overlay, updater |
| `frontend/linux/` | Runner with a C++ implementation of the same plugin MethodChannel |
| `frontend/test/` | 91 test files, goldens |

## Documents

| Document | ID | Scope | Design status | Implementation |
|---|---|---|---|---|
| [app_architecture.md](app_architecture.md) | PAI-FE-001 | Composition root, state management, auth storage, platforms | Approved (as built) | Implemented |
| [api_client_and_realtime.md](api_client_and_realtime.md) | PAI-FE-002 | `ApiClient`, `X-PAI-Device-Id`, SSE, device WS, terminal socket | Approved (as built) | Implemented |
| [device_plugin_runtime.md](device_plugin_runtime.md) | PAI-FE-003 | Plugin install/enable/permissions, native ABI bridge, self-update | Approved (as built) | Partially Implemented (native side not run) |
| [feature_screens.md](feature_screens.md) | PAI-FE-004 | Folder table with audit coverage | Approved (as built) | Partially Implemented (sampled) |
| [testing_and_goldens.md](testing_and_goldens.md) | PAI-FE-005 | Test layout, goldens, run results | Approved (as built) | Partially Implemented (2 failing goldens) |

None is marked Verified: tests were run only for six folders and two goldens fail.

## Related ADRs

None. Candidates: state management (drop unused Riverpod or adopt it), secure token storage.

## Gaps and issues found (2026-12-11)

| Type | Severity | Finding | Where |
|---|---|---|---|
| debt | Low | `flutter_riverpod`/`riverpod` declared, never imported | `frontend/pubspec.yaml:37,47` |
| gap | Medium | Login JWT stored in `SharedPreferences` (plaintext on Linux), no secure storage | `lib/auth/auth_service.dart:74-102` |
| mismatch | Low | CLAUDE.md says `flutter analyze` is clean; 129 info findings | analyze run |
| bug/debt | Low | 2 golden tests fail locally (0.31% pixel diff); CI skips goldens via `PAI_SKIP_GOLDENS` | `test/tasks/tasks_goldens_test.dart`, `test/flutter_test_config.dart` |
| debt | Low | Device WS reconnect is a fixed 5 s with a misleading "backoff" log | `lib/device/device_connection_service.dart:233,755` |
| debt | Low | Empty stray file `lib/test.dart`; `app.dart` is a 1.5k-line wiring class | `lib/test.dart`, `lib/app.dart` |
| gap | Low | Device WS auth token is in the URL query | `device_connection_service.dart:58` (needs verification that server logs omit it) |

## What was NOT audited

`schedules/`, `documents/` (incl. `path_jail.dart`), `channels/`, `watch/`, `transfer/`, `agents/`, `overlay/`,
`notifications/`, `profile/`, `help/`, `models/`, `services/voice/`, most of `ui/` (sampled by size only), `updates/` crypto
(README only), Kotlin accessibility/overlay/permission code, `linux/runner` C++, Firebase setup. Tests in those folders,
`test/ui`, `test/updates`, `test/voice`, `test/permissions` were not run. Nothing was run on a device.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Architecture-level audit; five documents |
