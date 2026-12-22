# Client Security Review

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-007 |
| Title | Client Security Review |
| Module | [13 Frontend](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially Implemented (code read; path_jail and the full Flutter suite RUN; nothing run on a device) |
| Owner | Frontend |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related Documents | [android_native_audit.md](android_native_audit.md), [app_architecture.md](app_architecture.md), [api_client_and_realtime.md](api_client_and_realtime.md), [testing_and_goldens.md](testing_and_goldens.md) |
| Related ADRs | none yet |
| Implementation References | see the evidence column of each table |

Evidence labels: **confirmed** = read at file:line or ran it; **unverified** = reasoned from code, not run on a device.

## 2. Where secrets live

| Secret | Where | Evidence |
|---|---|---|
| Login JWT, user id, e-mail | `SharedPreferences` keys `auth_token`, `auth_user_id`, `auth_email` (plaintext XML on Android, plaintext JSON under `~/.local/share` on Linux). No `flutter_secure_storage` in `pubspec.yaml`. Cleared on logout and on a 401 (`handleUnauthorized`). Android Auto Backup not disabled (PAI-FE-006). | `lib/auth/auth_service.dart:24-26,74-102,113-118`; confirmed |
| Device-scoped JWT (managed containers) | Not in the app: only the device agent keeps it. | n/a |
| Password | Not stored; sent in the login/register body only. `debugPrint('login email=$email')` logs the e-mail (not the password). | `auth_service.dart:130,164` |
| FCM token | In memory; printed with `debugPrint` (kept in release builds) and sent in the query string of `DELETE /devices/{id}/push-token?token=` | `lib/notifications/push_service.dart:137,174` |
| Server address | `server.base_url` in prefs; a user can enter `http://` | `lib/config/app_config.dart` |
| `.env` | Listed under `flutter: assets:` and loaded by `flutter_dotenv` in `main.dart`, but `dotenv.env`/`dotenv.get` is never called (grep), and the base URL really comes from `--dart-define API_BASE_URL`. Whatever is in a developer's `.env` (gitignored; local one has `API_BASE_URL`, `WS_URL`) is packed into the APK. Dead config plus a leak vector. | `pubspec.yaml` assets; `lib/main.dart:10`; confirmed |
| Update signing PUBLIC key | `lib/updates/trusted_keys.dart` (one key). The README of `lib/updates` still says "no key is the shipped state": stale. | read |

Log redaction: `lib/core/redact.dart` (`redactUrl`) masks `token=` for WebSocket URLs; the grep for log lines containing token/password/secret found only the FCM line above. Stack traces from `ApiException` log `e.body` (server error bodies) in schedule/confirmation services: those can contain request details but not the JWT.

## 3. Tokens in WebSocket URLs

`device_connection_service.dart:58`, `chat/chat_status_service.dart:119`, `services/voice/voice_socket.dart:57` and `tasks/confirmation_service.dart:49` open `ws(s)://.../?token=<7-day login JWT>`. The terminal and live-log channels use a single-use ticket instead. Server side: `AuthMiddleware` accepts `?token=` (`src/pai/api/middleware/auth.py:80`); a search of `src/pai/server`, `observability` and `utils` found no redaction of query strings in access logs, and uvicorn's default access log prints the request line (unverified: not run). Consequence: a long-lived login token can land in server/proxy logs. Recommended: use the ticket mechanism everywhere or redact `token=` in the access log.

## 4. TLS and cleartext

No certificate pinning, no custom `SecurityContext`, no bad-certificate callbacks (so default platform validation applies). `http://`/`ws://` are accepted for the server address (inference in PAI-FE-006: `dart:io` ignores Android's cleartext policy). Update downloads are https-only with a host allow-list re-checked on every redirect (`update_download.dart:33-45,127-132`).

## 5. Approvals: does the dialog show the real parameters? Is anything auto-approved or cached?

Files: `lib/ui/plugins/permissions/confirmation_dialog.dart`, `lib/plugins/permissions/permission_models.dart`, `lib/tasks/confirmation_service.dart`, `lib/overlay/overlay_controller.dart`, `lib/ui/chat/chat_screen.dart:119-135`.

- **No auto-approve, no client-side approval cache** (grep `autoApprove`, `.confirm()`: confirmed). The only callers of `confirmWith`/`deny` are the dialog and the overlay; Deny holds initial focus, "Allow once" is preselected, `barrierDismissible: false`. Remembering (session/always) is entirely the server's grant; the client sends `scope`, `binding`, `days`. The legacy `ConfirmationService.confirm()` (empty body = once, errors swallowed) has no caller in `lib/` (dead code).
- **Scopes come from the server**: `allowed_scopes` defaults to once, `once` is always inserted; a legacy event without a `confirmation` block gets a once-only request built from the raw parameters. Confirmed (`permission_models.dart:164-190`).
- **Shell pinning matches CLAUDE.md**: `required_binding_keys` are pre-checked and locked, `_pinned` hides "Any parameters" and demotes `any` to `keys` (`confirmation_dialog.dart:67,73,303-310`). The server refuses unpinned grants anyway.
- **Truncation (Medium)**: the dialog prints `value_preview` as given; the server cuts every value at 120 characters (`src/pai/security/consent/binding.py` `PREVIEW_MAX=120`), and the Dart legacy path cuts at 120 too (`permission_models.dart:258`). A `shell.exec` command longer than 120 characters is approved by exact binding while its tail is not shown; the same for any long path/URL/text parameter. Parameters whose NAME contains token/password/secret/key/credential/cookie are shown as bullets (intended).
- **`untrusted_inputs` is ignored (gap)**: the server sends `ConfirmationInfo.untrusted_inputs` (tainted parameter names; the run can only be approved once). The Dart model never parses it (grep `untrusted` in `lib/`), so the dialog does not tell the user that a value came from a web page/file/model text. The restriction still holds because the server limits `allowed_scopes`.
- **Overlay**: first three parameters only; approves `session`/`always` with the server's default binding (ANY for `computer.*`) without a binding picker; stale-checked against the server. See PAI-FE-006.
- A second `task.confirmation_requested` replaces `_pending` in `ConfirmationService` (single slot): the first prompt disappears from the client while it still waits on the server until its own timeout (Low, unverified at runtime).
- Confirmation frames from another device are dropped when `requested_by_device != api.deviceId` (`confirmation_service.dart:124-125`): as designed, but if `api.deviceId` is null (not registered yet) the prompt IS shown on every device.

## 6. URL launching, WebView, deep links

No WebView package. `url_launcher` is used once, in `markdown_message.dart`: only `http`, `https`, `mailto`; credentials in the URL, control characters/whitespace and hostless URLs are rejected; images are never auto-loaded; a confirmation dialog shows the real URL/host before `launchUrl(... externalApplication)`. Tests `test/chat/markdown_*` (hostile content) ran: they fail only on golden pixels (see PAI-FE-005). No custom URL scheme or `https` app link, so no deep-link attack surface; notification taps carry only `type == schedule_reminder` data.

## 7. Update crypto (Dart port of `device/src/pai_update`)

`update_verifier.dart` read in full: Ed25519 over `DOMAIN + payload`, strict base64, signature verified BEFORE the payload is parsed, threshold of DISTINCT trusted non-revoked keys, trust-store key id must equal `sha256(pub)[:16]`, empty store refuses everything, then schema, channel-confusion, expiry and sequence checks (`sequence < last` is rejected; equal is allowed, same as the Python side). Sequence is stored per channel (`update_service.dart:356-358`). Download: https, host allow-list, manual redirects (max 5), `.part` resume, hard cap at the signed size, sha256 + size before rename; native re-hash (PAI-FE-006). `test/updates` (including shared `vectors.json`) ran with the full suite and passed. Key rotation relies on shipping a new app build. No findings beyond the stale README.

## 8. path_jail (`lib/documents/path_jail.dart`) - read and ran its tests, plus adversarial cases

`test/documents/path_jail_test.dart` passed in the full run. Adversarial cases were run in a scratch copy of the file (`dart run`, temp directory, not in the repo):

| Case | Result |
|---|---|
| prefix sibling (`/allowedX` vs `/allowed`), relative path, empty path, NUL byte, wrong case | all refused (correct) |
| trailing slash on a root | works |
| denied folder that is a PARENT of an allowed root (denied `/a`, allowed `/a/sub`) | allowed (by design: a more specific allowed root beats a shorter denied folder) |
| `allowed/sub/lnk/../secret.txt` where `lnk -> /other/deep` | **`allows()` returns true** while the OS opens `/other/secret.txt` (outside the root): `canonicalPath` removes `..` LEXICALLY before resolving symlinks, which is not what the kernel does. |
| dangling symlink inside root pointing outside; self-referencing symlink loop | `allows()` returns true (resolution failure falls back to the unresolved path) |

Impact: `allows()` is used only by tests; production code calls `insideCanonical` on paths taken from `Directory.list(followLinks: false)` entries (`document_indexer.dart` `walkAllowed`, which also re-canonicalises symlinked files and requires the target to be a file) and `transfer_policy.dart` first rejects any `..` segment. So the lexical flaw is latent, not exploitable today (Low). A symlink swapped between check and read (TOCTOU) is not defended; the indexer stats `real` right after the check. Suggested fix: resolve each segment in order (`Link.resolveSymbolicLinksSync` on the longest existing prefix first, then apply `..`), treat a dangling link as outside, and add the two cases above to `path_jail_test.dart`.

## 9. Plugin archive extraction (`plugin_installer.dart:637-715`)

Rejects absolute names, `..`/`.` segments and entries that resolve outside the destination, rejects symlink/hardlink entries; but reads the whole tar.gz into memory (`readAsBytes`, `GZipDecoder().decodeBytes`) with no size or entry-count cap (decompression bomb, Low) and does not strip setuid bits (Dart `writeAsBytes` does not set modes, so not applicable).

## 10. Other checks

- Transfers (`lib/transfer/*`): policy rejects `..`, system folders, secret folders (`~/.ssh`...), requires the Files plugin and its allowed/denied folders, size cap 1 GiB, chunk checksum, exclusive create of the target (`create(exclusive: true)`), never overwrites. Read, not run beyond `test/transfer` (passed).
- Models vs backend: every literal endpoint path used by the app exists in the backend route list (scripted comparison over 94 literal paths; the unmatched ones were variable-base paths `schedules`, devices, `/tasks/{id}/{pause|resume|cancel|retry}`, all of which exist). Shape drift found: `ScheduleOut.last_task_id` is ignored by `lib/models/schedule.dart` (the UI cannot link a run to its task); the control-ack keys `op`/`operation` mismatch is ISS-0108 (confirmed).

## 11. Findings summary

| # | Type | Severity | Finding |
|---|---|---|---|
| S1 | gap | Medium | JWT in plaintext prefs + Auto Backup on |
| S2 | gap | Medium | Login JWT in the URL of four WebSockets; no access-log redaction found |
| S3 | gap | Medium | Approval preview truncated at 120 characters (exact-bound long commands not fully shown); overlay shows 3 params |
| S4 | gap | Low | `untrusted_inputs` not parsed or shown |
| S5 | design | Medium | Plugin artifacts: checksum from the same backend, no signature |
| S6 | debt | Low | `.env` shipped as an asset, never read |
| S7 | gap | Low | FCM token logged and sent in a query string |
| S8 | bug | Low | `PathJail.allows` lexical `..` and dangling-link flaws (latent) |
| S9 | debt | Low | Plugin tar.gz extracted fully in memory, no caps |
| S10 | doc | Low | `lib/updates/README.md` says no trusted key is shipped; one is |

## 12. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | First version | Deep audit |
| 2026-12-22 | 1.1 | Pinned parameters (`BOUND_PARAMETERS`) are previewed whole up to 4000 characters (`PINNED_PREVIEW_MAX`), other values still cut at 120; test `tests/consent/test_shell_command_binding.py`. Open: the overlay's 3-parameter limit, default binding for `computer.*` | ISS-0124 |
| 2026-12-22 | 1.2 | `PluginInstaller` refuses archives over 200 MB, expanding over 512 MB (gzip trailer read first) or over 20000 entries; signing still open | ISS-0125 |
