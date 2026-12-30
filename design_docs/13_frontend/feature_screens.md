# Feature Folders and Screens

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-004 |
| Title | Feature folders and screens (map with status) |
| Module | [13 Frontend](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (every Dart folder now audited at the level in the Audit column; `ui/` partly; nothing run on a device) |
| Owner | Frontend |
| Created / Updated | 2026-12-11 / 2026-12-30 |
| Version | 1.3 |
| Related Documents | [app_architecture.md](app_architecture.md), [api_client_and_realtime.md](api_client_and_realtime.md), [device_plugin_runtime.md](device_plugin_runtime.md) |
| Related ADRs | none yet |
| Implementation References | `frontend/lib/<folder>` and `frontend/lib/ui/<folder>` |

## 2. Layout rule

Non-UI logic (API wrapper, models, services) is in `lib/<feature>/`; widgets are in `lib/ui/<feature>/` (77 files, 20.4k lines in total). `lib/models/` holds shared data models (6 files).

## 3. Folder table (files / lines of Dart in `lib/<folder>`, test files in `test/<folder>`)

Audit column: **read** = opened and understood; **deep** = line level plus tests run (2026-12-11 full `flutter test`, see [testing_and_goldens.md](testing_and_goldens.md)); **sampled** = key files only; **unaudited** = only counted/listed.

| Folder | Files / lines | Tests | Purpose | Audit |
|---|---|---|---|---|
| `app.dart`, `main.dart` | 1503 + 21 | - | Composition root | read (PAI-FE-001); `main.dart` loads `.env` that nothing reads |
| `core/` | 3 / 359 | 1 | `ApiClient`, `app_version.dart`, `redact.dart` | read (api_client) |
| `auth/` | 1 / 206 | 2 files import it | Login state, token in SharedPreferences | deep (PAI-FE-007 sec. 2) |
| `config/` | 2 / 241 | 2 | Base URL and saved server | read |
| `chat/` | 8 / 948 | 13 | SSE chat stream, slash commands, attachments, dictation | sampled |
| `tasks/` | 7 / 1730 | 6 | Task model, SSE feed, confirmation service | read; `confirmation_service.dart` deep (single pending slot, dead `confirm()`) |
| `device/`, `protocol/` | 5 / 1168, 1 / 133 | 2, 0 own | Registration, device WebSocket, remote switches | read |
| `plugins/` | 26 / 6795 | 11 + 5 + 2 | Catalog/install/enable/runtime | read; `plugin_installer` extraction and checksum deep (PAI-FE-007 sec. 9) |
| `updates/` | 10 / 2408 | 5 | Signed Android self-update | deep for `update_verifier`, `update_download`, `trusted_keys`, README vs code; `update_policy`/`update_version` sampled |
| `schedules/` | 4 / 768 | 3 | Schedule API and service | deep for endpoints and model vs `ScheduleOut` (`last_task_id` ignored); editor UI sampled |
| `documents/` | 8 / 1234 | 8 | On-device indexer, `path_jail`, uploads | deep for `path_jail.dart`, walker in `document_indexer.dart`; chunker/extractors sampled (tests pass) |
| `channels/` | 5 / 750 | 3 | Live log channels (ticket + WS) | sampled: ticket auth confirmed (`channel_session.dart:108-120`) |
| `watch/` | 1 / 144 | 1 | Watches API | sampled |
| `transfer/` | 4 / 624 | 4 | Transfer handler/policy/tracker | deep for policy and download write path (exclusive create, no overwrite) |
| `agents/` | 2 | 2 | Agent recovery/service | sampled (used by overlay) |
| `overlay/` | 1 | 1 | Floating-button controller | deep (PAI-FE-006 sec. 4) |
| `notifications/` | 2 | 0 | Push (FCM) and local notifications | read `push_service.dart`; NO tests |
| `profile/` | 3 | 2 | Account services | sampled (endpoints verified against routes) |
| `help/` | 1 | 1 | Help content | unaudited (static text) |
| `models/` | 6 | covered through 23 test files | Shared models | schedule compared with backend; `device.dart` and others unaudited |
| `services/voice/` | 4 / 1354 | 5 (`test/voice`) | Realtime voice | sampled: URL carries the JWT (`voice_socket.dart:57`); audio IO unaudited |
| `terminal/`, `notes/`, `cloud_server/` | 2, 1, 1 | 1, 1, 1 | see section 4 | read |
| `ui/` | 77 / 20435 | 12 (`test/ui`) plus per-feature widget tests | All screens | deep for `confirmation_dialog.dart`, `markdown_message.dart`/`markdown_safety.dart`; the other ~70 files unaudited (counted by size only; largest `chat_screen` 1094, `plugin_test_screen` 1086, `profile_screen` 1072) |
| `android/` Kotlin, JNI | 14 files / 1865 + 219 C++ | 0 | Plugin host, overlay, updater | deep (PAI-FE-006) |
| `linux/runner/agent` C++ | 7 files | 1 native test (not built) | Same channel, permissions | read (PAI-FE-006 sec. 7) |

Untested or thinly tested (from the test mapping): `notifications/` (0), `auth/` (indirect only), `protocol/` (1 incidental), Kotlin/JNI (0), `ui/` screens other than chat/tasks/schedules/permissions/voice/profile sections (no per-screen test for `agents`, `channels`, `documents`, `help`, `transfers`, `watches` screens beyond their own feature folders' tests).

Dead/odd files: `lib/test.dart` (0 bytes), `ConfirmationService.confirm()` (no caller), `flutter_riverpod`/`riverpod` (no import), `flutter_dotenv` loaded but unused. TODO/FIXME/HACK in `lib`, `android`, `linux`: none (only a `mkdtemp` template `XXXXXX` in a C++ test).

## 4. CLAUDE.md claim checks for screens

- **Notes screen 403 behavior: confirmed.** `ui/notes/notes_screen.dart:78-82` treats HTTP 403 with `detail.code == 'notes_plugin_disabled'` as "plugin off" (the screen shows a "turned off" page); any other error shows a generic load error. Test `test/notes/notes_screen_test.dart` passed.
- **Terminal client: confirmed.** Password re-entered per session, ticket in the stream URL, login token not in it (PAI-FE-002 3.4); `test/terminal/terminal_test.dart` passed.
- **Cloud server section: confirmed.** `CloudServerController` calls `/servers/options`, `/servers/me`, `POST /servers`, `/servers/me/start|stop`, `DELETE /servers/me`, `PATCH /servers/me`, `/servers/me/logs` (`cloud_server.dart:261-343`), expects `managed_server.update` frames with a slow poll as fallback; `test/cloud_server` and `test/ui/cloud_server_section_test.dart` (the latter not run) exist.
- **"Notes: lists, reads, creates, edits/renames, deletes"**: `NotesApi` declares list, create, update and delete (`notes_api.dart:64,115`): confirmed.

## 5. Known limitations

- Folders marked unaudited have no status claim here.
- Screens were not exercised on a device or emulator.

- **Editing a sent message** (ISS-0507) deletes it and everything after it, and the chat goes on from the new text in the same chat. Limits:
  - What PAI did for a removed message is not undone, and what it learned about the user from it stays.
  - Files sent with the old message are not attached again (the bar above the composer says so).
  - A chat in which a request is still running is not edited (409): stop it first.
  - "Try again" as the edited text can still refer to the plan of a removed message, since plan records are kept.

## 6. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First audited document | Audit pass |
| 2026-12-11 | 1.1 | Deep audit: every folder audited or explicitly unaudited; dead code and test gaps listed | Deep audit |
| 2026-12-30 | 1.2 | Copy and Edit under chat messages (`ui/chat/message_actions.dart`, web `message-actions.js`) | ISS-0499 |
| 2026-12-30 | 1.3 | Edit replaces the message and everything after it, in the same chat | ISS-0507 |
