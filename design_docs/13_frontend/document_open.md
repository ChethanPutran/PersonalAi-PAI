# Opening a document from the Documents tab

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-FE-015 |
| Title | Open a document: simple types in an in-app viewer, every other type in the device's own app |
| Module | [13 Frontend](README.md) |
| Status | Approved |
| Owner | Chethan |
| Created | 2027-01-02 |
| Last Updated | 2027-01-02 |
| Version | 1.0 |
| Related Documents | [PAI-FE-011 two looks](ui_redesign.md), [PAI-FE-006 Android native audit](android_native_audit.md), [PAI-FE-007 client security review](client_security_review.md) |
| Related ADRs | none |
| Implementation References | `frontend/lib/documents/document_view.dart` (which types, previews, CSV reader), `frontend/lib/documents/document_opener.dart` (`DocumentOpener`, `PlatformSystemOpener`), `frontend/lib/ui/documents/document_viewer.dart` (`DocumentViewer`), `frontend/lib/ui/documents/documents_screen.dart` (`_openDoc`), `frontend/lib/ui/documents/documents_quiet.dart`, `frontend/android/app/src/main/kotlin/com/example/pai_mobile/files/FileOpener.kt`, `frontend/android/app/src/main/res/xml/pai_open_paths.xml`, `AndroidManifest.xml` (FileProvider) |

## 2. Problem Statement

The Documents tab listed a file's facts and actions (ask, summarize, index, download, delete) but had no way to look at
the file. The only route was Download: the system save dialog, then finding the copy and opening it by hand, leaving a
copy behind. The HUD look did not even offer Download. Files PAI makes (`document.create`, generated images, OCR text)
land in the same list, so "let me see what PAI wrote" had no one-tap answer.

## 3. Goals and Non-Goals

### Goals
- One **Open** action on every file, in both looks, phone and desktop.
- Simple types are shown inside the app (quick look, no app switch): text of common extensions, Markdown (rendered),
  CSV/TSV as a table, pictures.
- Every other type (PDF, Word, Excel, PowerPoint, audio, video...) is handed to the device's default app for it, which
  shows it faithfully. The in-app viewer also offers "Open in another app" and Download.
- Nothing that can run code when opened is ever handed to another app.

### Non-Goals
- Rendering PDF, Word or Excel in the app (owner decision 2027-01-02: fidelity would be poor for the effort; the
  device's app does it better).
- Editing in the viewer; server changes (the existing owner-only `GET /documents/uploads/{id}/download` is used).
- The web user pages (no Documents page there yet).

## 4. Current Implementation

Before this change: `DocumentUploadsApi.download` fetched the bytes and `saveWithDialog` saved them (quiet look only).

## 5. Proposed Design

### Which way a file opens (`document_view.dart`, pure)
- `previewKindFor(name)`: `md`/`markdown` = Markdown, `csv`/`tsv` = table, `png jpg jpeg gif webp bmp` = picture, a
  list of text extensions (logs, config, source code, and HTML/SVG/XML/JS as SOURCE) = text; anything else = null.
- `mayOpenOutside(name)`: false for types a default app would execute or render with scripts: HTML, SVG, XML/XSL, JS,
  shell and script files, `.desktop`, installers and programs, macro-enabled Office files (a superset of the server's
  `BLOCKED_EXTENSIONS`, repeated so the app does not rely on the server alone).
- `buildPreview(name, bytes)`: text is UTF-8 (malformed bytes shown as �, BOM dropped); a NUL byte in the first 8 KB
  = not text (the server's own test) and the file goes to its app instead. Limits, each stated to the user when hit:
  text 200 000 characters, table 500 rows x 40 columns (every row still counted), pictures 20 MB (larger ones go to
  the device's app).
- CSV is read by a small RFC 4180 parser (quoted cells, `""`, line breaks inside quotes, CRLF).

### Open (`_openDoc` in the screen)
1. Refused at once, without a download, when the type is neither previewable nor allowed outside (a program).
2. Files over 10 MB ask first ("Open a large file?").
3. Fetch the bytes; a preview opens `DocumentViewer`; otherwise the bytes go to `DocumentOpener`.
4. Outcomes are plain sentences: no app for the type, refused type, not available on this platform, failed.

### The viewer (`DocumentViewer`)
HUD: `HudScaffold` + `HudAppBar` with icon actions. Quiet: a header with back, name, Open in another app, Download.
Markdown uses the chat's hostile-input-safe `MarkdownMessage` (no raw HTML, links confirmed before opening, remote
pictures only on tap, so a document cannot ping a tracker by being viewed). Text is `SelectableText` in the mono font.
The table is fixed-width columns in a lazy list. Pictures are `Image.memory` in an `InteractiveViewer`.

### Handing a file to another app (`DocumentOpener`)
- The copy goes to `<temporary directory>/pai_open/<doc id>/<safe name>` (`safeFileName`: no folders, no control or
  bidi characters, no leading dots, 120 characters with the extension kept). Copies older than 24 h are deleted on the
  next open (the other app may still be reading a recent one).
- Android: channel `pai/open_file` -> `FileOpener.kt`. It shares only a file whose canonical path is inside
  `cacheDir/pai_open/`, through a FileProvider (authority `<applicationId>.pai_open`, not exported, the provider's
  paths file names only that folder), as `ACTION_VIEW` with READ permission only and the MIME type from the
  extension. No app = `no_app`.
- Linux `xdg-open`, macOS `open` (exit code mapped; still running after 5 s = opened), Windows url_launcher. The web
  build reports "not available".

### Security and Reliability
- Only the owner's own files (the download route is owner-only; unchanged).
- The copy is in the app's private cache, readable by the one app it is handed to (Android) or by the user's desktop
  session (Linux, same as Download).
- No raw `file://` URI leaves the Android app; no write permission is granted.
- Active content is shown as source, never run or rendered as a page.

## 6. Design Alternatives

| Option | Why not (alone) |
|---|---|
| Full in-app viewer for every type | PDF/Word/Excel fidelity poor in Flutter, large dependencies, more attack surface |
| Download only (before) | Save dialog and a leftover copy for a quick look |
| `open_filex`-style package | A dependency for ~60 lines of Kotlin; we keep control of what the FileProvider shares |

## 7. Implementation Plan

| Step | What | Status | Where |
|---|---|---|---|
| 1 | Type rules, previews, CSV reader | Done | `lib/documents/document_view.dart` |
| 2 | Opener + platform channel + FileProvider | Done | `document_opener.dart`, `FileOpener.kt`, manifest |
| 3 | Viewer, both looks | Done | `lib/ui/documents/document_viewer.dart` |
| 4 | Open on every file (HUD card also gets Download) | Done | `documents_screen.dart`, `documents_quiet.dart` |

## 8. Implementation Status

Implemented 2027-01-02 (branch `feat/documents-open`). Not yet tried on a real phone or desktop.

## 9. Testing and Validation

- `frontend/test/documents/document_view_test.dart`: type rules, previews and limits, CSV, the opener (private copy,
  safe names, refused types write nothing, old copies swept).
- `frontend/test/documents/documents_open_test.dart`: both looks: Markdown and CSV in the viewer, PDF to the device's
  app, HTML as source without "Open in another app", a program refused without a download, no-app message, large-file
  question; quiet phone card.
- `frontend/android/app/src/test/kotlin/com/example/pai_mobile/files/FileOpenerTest.kt`: only files under the open
  folder are shared (`..`, sibling folder names), MIME fallback.
- Goldens `quiet_documents_*` and the HUD documents screen regenerated for the new Open action.

## 10. Known Limitations and Future Work

- The bytes are held in memory to preview or write them (files are at most 25 MB on upload; a generated video may be
  larger).
- Opening does not check for a metered connection; the large-file question is by size only.
- Old `.doc`/`.xls` and other types open only if the device has an app for them.

## 11. Change History

| Date | Version | Change | Reason |
|---|---|---|---|
| 2027-01-02 | 1.0 | Initial design and implementation | Owner: "how can I view the document?" |

## 12. References

- [PAI-FE-011](ui_redesign.md) (both looks), `src/pai/documents/formats.py` (`BLOCKED_EXTENSIONS`).
