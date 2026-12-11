# Feature Folders and Screens

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-004 |
| Title | Feature folders and screens (map with status) |
| Module | [13 Frontend](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (sampled, see the Audit column) |
| Owner | Frontend |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [app_architecture.md](app_architecture.md), [api_client_and_realtime.md](api_client_and_realtime.md), [device_plugin_runtime.md](device_plugin_runtime.md) |
| Related ADRs | none yet |
| Implementation References | `frontend/lib/<folder>` and `frontend/lib/ui/<folder>` |

## 2. Layout rule

Non-UI logic (API wrapper, models, services) is in `lib/<feature>/`; widgets are in `lib/ui/<feature>/` (77 files, 20.4k lines in total). `lib/models/` holds shared data models (6 files).

## 3. Folder table (files / lines of Dart in `lib/<folder>`, test files in `test/<folder>`)

Audit column: **read** = opened and understood; **sampled** = headers and key functions only; **not audited** = only counted.

| Folder | Files / lines | Tests | Purpose | Audit |
|---|---|---|---|---|
| `app.dart`, `main.dart` | 1503 + 21 | - | Composition root | read (PAI-FE-001) |
| `core/` | 3 / 359 | 1 | `ApiClient`, `app_version.dart`, `redact.dart` | read (api_client) |
| `auth/`, `config/` | 1 / 206, 2 / 241 | 2 (config) | Login state; base URL and saved server | sampled |
| `chat/` | 8 / 948 | 13 | SSE chat stream, slash commands, attachments, dictation, drag-and-drop | sampled (sse_client, chat_service) |
| `tasks/` | 7 / 1730 | 6 | Task model, SSE feed, confirmation, local task runner | read (task_events, task_event_stream) |
| `device/`, `protocol/` | 5 / 1168, 1 / 133 | 2 | Registration, device WebSocket, remote switches, wire enums | read (connection, remote_access) |
| `plugins/` | 26 / 6795 | 11 + 5 (permissions) + 2 (settings) | Plugin catalog/install/enable/runtime | read at class level (PAI-FE-003) |
| `updates/` | 10 / 2408 | 5 | Signed Android self-update | sampled (README, verifier header) |
| `notes/` | 1 / 118 | 1 | `/notes` API | read |
| `terminal/` | 2 / 236 | 1 | Terminal session over WebSocket (xterm) | read |
| `cloud_server/` | 1 / 442 | 1 (+ `test/ui/cloud_server_section_test.dart`) | Managed-server controller | read |
| `schedules/` | 4 / 768 | 3 | Schedule API and service | not audited |
| `documents/` | 8 / 1234 | 8 | On-device document indexer (chunker, extractors, `path_jail`) and uploads | not audited (note: `path_jail.dart` is security relevant) |
| `channels/`, `watch/`, `transfer/` | 5 / 750, 1 / 144, 4 / 624 | 3, 1, 4 | Live log channels, watches API, file transfer handler/tracker/policy | not audited |
| `agents/`, `overlay/`, `notifications/`, `profile/`, `help/`, `models/` | 2, 1, 2, 3, 1, 6 | 2, 1, 0, 2, 1, 0 | Agent recovery; Android floating overlay; push/local notifications; account; help | not audited |
| `services/voice/` | 4 / 1354 | 4 (`test/voice`) | Realtime voice audio IO | not audited |
| `ui/` | 77 / 20435 | 12 (`test/ui`) | All screens; largest: `chat_screen` 1094, `plugin_test_screen` 1086, `profile_screen` 1072, `plugins_screen` 921, `schedule_editor_sheet` 912 | sampled by size only |

## 4. CLAUDE.md claim checks for screens

- **Notes screen 403 behavior: confirmed.** `ui/notes/notes_screen.dart:78-82` treats HTTP 403 with `detail.code == 'notes_plugin_disabled'` as "plugin off" (the screen shows a "turned off" page); any other error shows a generic load error. Test `test/notes/notes_screen_test.dart` passed.
- **Terminal client: confirmed.** Password re-entered per session, ticket in the stream URL, login token not in it (PAI-FE-002 3.4); `test/terminal/terminal_test.dart` passed.
- **Cloud server section: confirmed.** `CloudServerController` calls `/servers/options`, `/servers/me`, `POST /servers`, `/servers/me/start|stop`, `DELETE /servers/me`, `PATCH /servers/me`, `/servers/me/logs` (`cloud_server.dart:261-343`), expects `managed_server.update` frames with a slow poll as fallback; `test/cloud_server` and `test/ui/cloud_server_section_test.dart` (the latter not run) exist.
- **"Notes: lists, reads, creates, edits/renames, deletes"**: `NotesApi` declares list, create, update and delete (`notes_api.dart:64,115`): confirmed.

## 5. Known limitations

- Folders marked not audited have no status claim here.
- Screens were not exercised on a device or emulator.

## 6. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited document | Audit pass |
