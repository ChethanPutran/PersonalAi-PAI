# 13 Frontend

| Field | Value |
|---|---|
| Document ID | PAI-FE-000 |
| Parent | [Design index](../INDEX.md) |
| Last audited | 2026-12-11 deep pass (all folders read or listed as unaudited; full `flutter test`: 1108 passed, 28 failed, all golden pixel diffs; `flutter analyze`: 129 info, 0 errors/warnings) |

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
| [testing_and_goldens.md](testing_and_goldens.md) | PAI-FE-005 | Test layout, goldens, run results | Approved (as built) | Partially Implemented (1108 pass, 28 golden pixel failures) |
| [android_native_audit.md](android_native_audit.md) | PAI-FE-006 | Manifest, accessibility/overlay, plugin host, JNI, updater, Linux runner | Approved (as built) | Partially Implemented (read, never run) |
| [client_security_review.md](client_security_review.md) | PAI-FE-007 | Token storage, WS tokens, approvals, path_jail, update crypto | Approved (as built) | Partially Implemented (path_jail and suite run) |
| [home_command_center.md](home_command_center.md) | PAI-FE-008 | Home, Devices, live request view, capability groups, workflows | Approved | Partially Implemented (T1 to T5) |
| [parameterised_prompts.md](parameterised_prompts.md) | PAI-FE-009 | Saved prompts with fill-in blanks | Approved | Implemented |
| [first_run_server_setup.md](first_run_server_setup.md) | PAI-FE-010 | Ask for the server on first run, say when it is unreachable | Proposed | Not started |
| [ui_redesign.md](ui_redesign.md) | PAI-FE-011 | Two looks (quiet, HUD) chosen by the server, design tokens, motion, screen redesign | Approved | Partially Implemented (every app board; web and admin pending) |
| [voice_call_bubble.md](voice_call_bubble.md) | PAI-FE-012 | Voice call kept running behind a floating bubble (app, Android background, over other apps) | Approved | Implemented (Android part compiled, not run on a device; web: limitation) |
| [activity_feed.md](activity_feed.md) | PAI-FE-014 | Coding-agent-style activity feed in the chat: each step as an action, device, time and a code-built result line (app, both looks, and web) | Approved | Implemented (not run against a live stack) |
| [document_open.md](document_open.md) | PAI-FE-015 | Open a document: text, Markdown, CSV and pictures in an in-app viewer, every other type in the device's own app (Android FileProvider, xdg-open); active content never handed out | Approved | Implemented (not tried on a real device) |
| [pai_dev_desktop.md](pai_dev_desktop.md) | PAI-FE-016 | PAI Dev: a second Linux desktop app rebuilt from the checkout, beside the released one (runtime app id, own data), and the README tour GIF | Approved | Implemented (web-app frames still missing) |
| [request_timing.md](request_timing.md) | PAI-FE-013 | Time of each stage and step and the request's total in the chat progress (app, both looks, and web) | Approved | Implemented (not run against a live stack) |

None is marked Verified: the full Dart suite was run (1108 passed, 28 golden failures) and `path_jail` was exercised, but nothing ran on a device.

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

## Deep audit 2026-12-11 (summary)

New findings are in [client_security_review.md](client_security_review.md) and [android_native_audit.md](android_native_audit.md): JWT in plaintext prefs with Auto Backup on, login JWT in four WebSocket URLs, approval previews cut at 120 characters and `untrusted_inputs` not shown, plugin artifacts without a signature, `result.success` on the IO thread and a native destroy/invoke race, `.env` shipped but unread, `PathJail.allows` lexical `..` flaw (latent). Confirmed: ISS-0048, 0049, 0050, 0052, 0054, 0055, 0108; ISS-0051 is larger than reported (28 failing goldens); ISS-0053 is wider (four sockets).

## What was NOT audited

Nothing was built or run on a device or emulator (Kotlin, JNI, accessibility, overlay, Firebase push). Still unaudited: about 70 of the 77 `ui/` widget files (only `confirmation_dialog`, `markdown_*` were read), `services/voice/audio_io.dart`, `help/`, `models/` other than `schedule.dart`, `chat/` beyond its SSE client, and the Linux C++ test was not built.

## Change history

| Date | Version | Change |
|---|---|---|
| 2026-12-11 | 0.1 | Module map created |
| 2026-12-11 | 1.0 | Architecture-level audit; five documents |
| 2026-12-11 | 1.1 | Deep audit; PAI-FE-006 and PAI-FE-007 added |
| 2026-12-13 | 1.2 | PAI-FE-008 (Home and command center) added |
| 2026-12-13 | 1.3 | PAI-FE-010 (first-run server setup, proposed) added |
