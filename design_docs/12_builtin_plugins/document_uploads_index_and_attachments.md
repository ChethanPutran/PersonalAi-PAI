# Document uploads, index and chat attachments

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-005 |
| Title | Uploaded documents, the search index and files attached to a chat message |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Verified: `tests/documents/test_uploads.py` (8) and `test_chat_attachments.py` (10) passed 2026-12-11 |
| Created / Updated | 2026-12-11 / 2027-01-02 |
| Version | 1.5 |
| Related | [documents_and_formats](documents_and_formats.md), [document_ocr_and_ask](document_ocr_and_ask.md), [memory module (not yet written)](../05_memory_and_context/README.md) |
| Implementation references | `src/pai/documents/uploads.py` (`DocumentUploads`), `index.py` (`DocumentIndex`, `policy_from_effective`), `service.py` (`DocumentService`), `attachments.py`, `src/pai/api/routes/documents.py` |

## 2. Problem

Users hand PAI files from the app or the web; PAI must store them per user, make them searchable only when asked, and let a chat message
quote a file, without a file ever becoming an instruction or leaking across users.

## 3. Current implementation

**Uploads** (`uploads.py`): files live at `<dir>/<sha1(user_id)[:24]>/<doc_id>.bin` (+ `.json` record; the user id is never a path;
`doc_id` must match `doc_[0-9a-f]{16}`; blob mode 0600). Limits: 25 MB per file, 200 files per user, `uploads.max_bytes_per_user`
(default 1 GiB, all of a user's files; 409) and `uploads.max_concurrent_per_user` (default 2 uploads written at once; 429), 2 indexing jobs
in parallel. Rules at upload: name must have an extension, `BLOCKED_EXTENSIONS` refused (415), empty refused, pdf must start `%PDF`,
docx/xlsx must start `PK`. `upload_stream` (ISS-0444) writes the body to `<doc_id>.part` piece by piece (never the whole file in memory),
checks the cap and the space quota before the first byte (declared size) and on every piece (chunked bodies), checks the signature on the
first 4 bytes, renames the part file into place when complete and deletes it on any refusal, error or dropped connection; bytes being
written count toward the quota. `upload(bytes)` (generated and converted files) goes through the same path. An `edit` may not grow the
user's files past the quota. Every other request body is limited app-wide by `api.max_request_body_bytes` (default 4 MiB, FastAPI
`max_body_size`); the upload route (25 MB), transfer chunks (16 MB) and the admin speech test (64 MB) set their own larger caps.
Records load lazily; a job found `queued/indexing` after a restart becomes `stopped` with a reason. Someone else's file = 404 `file not found`.
`edit()` serialises per file with a lock, runs the change in a thread, keeps the previous bytes as `<id>.prev`, replaces atomically, and
drops a now-stale index of that file.

**Lifecycle**: `uploaded -> queued -> indexing -> indexed`; `stop` keeps what was indexed, `cancel` removes the partial index,
`unindex` removes the index but keeps the file, `delete` removes both. Uploading never indexes on its own; indexing starts only on request
(`POST /documents/uploads/{id}/index` or `document.index`). Extraction runs in a thread: text types, docx (regex over `document.xml`,
64 MB cap), xlsx (via `tables.read_workbook`, 2000 rows), pdf via the optional `pypdf` (encrypted PDFs refused; a scanned PDF has no text,
the error points to OCR, see [OCR](document_ocr_and_ask.md)). Chunks: paragraph-first, 1800 chars, 200 overlap; at most 2000 per file,
200 000 per user; embedded in batches of 32 so Stop/Cancel lands between batches.

**Index** (`DocumentIndex`, a vector-store collection): chunks tagged `user_id`, `device_id`, `path`, `ordinal`, `page`. Device files and
uploads share it; uploads use the pseudo device `server` (`SERVER_DEVICE_ID`) and a virtual path `/uploads/<id>/<name>`. Search is
per user and filtered by the device's CURRENT path policy at query time, so a chunk of a folder the user later removed is not returned;
uploads need no policy (`service.search_policies`: always the owner's). Devices only write/remove their own chunks and the owner must
own the device (`routes/documents.py:61-64`). The policy comes from the Files plugin's settings (`indexDocuments` must be on;
`FILES_PLUGIN_IDS = files, files_android, files_server`) and the target device's remote-use switch applies when the request comes from
elsewhere (`remote_access_denial`).

**Chat attachments** (`attachments.py`): `POST /chat` and `/chat/stream` accept up to 5 upload ids. Text is read once (12 000 chars per
file, 30 000 total), handed ONLY to the reply step as an `ATTACHED FILES` data block after `PromptGuard` escapes boundary tokens, never to
the planner; the stored message keeps `{id, name, truncated}`, never the text. Unknown/foreign ids fail with 404 before anything is stored.

**Made by PAI** (PAI-ORCH-047, section 6): a document PAI makes (`document.create`, `document.generate_*`, recognized text that is saved) is kept with a
`DocumentOrigin` (the chat it came from). The list returns `made_by_pai` and `session_id`, and the app shows "Made by PAI". `document.create` with
`if_exists: number` takes the first free name ("report (2).txt") where it otherwise refuses. Deleting the chat keeps the file and forgets the
chat (`DocumentUploads.forget_session`, step `files` of `chat_deletion/steps.py`).

**Download**: `GET /documents/uploads/{id}/download` returns the owner's file as `attachment` with `nosniff` and `no-store`.

## 4. Status with evidence

Implemented. Both test files passed in the module run (111 passed, 4 skipped). The chat prompt side (`chat.reply` v1.6.0+ `attachments_block`)
is listed in [prompt_registry_and_versions](../00_project_foundation/prompt_registry_and_versions.md); orchestrator wiring belongs to module 01.

## 5. Known limitations

- Device chunks and the `server` pseudo device share one namespace: a user device whose id is literally `server` would collide with the upload
  index and bypass the path policy (policy `{}`) for chunks it wrote. Affects only the owner's own data; needs verification whether device ids
  are client-chosen. Suggested: reserve the id at registration.
- Upload records are one JSON file each and loaded fully into memory at first use; the user directory is not cleaned if the process dies between blob and record write.
- `read_text` reads the whole `.bin` (25 MB max) into memory to extract; PDFs go through `pypdf` in a thread with no time limit.
- Indexing of images requires OCR first; chat attachments do not support images.
- `document.index all` indexes at most 20 files per call and processes them sequentially.
- The planner never sees an attachment's TEXT (by design, so a file cannot choose a capability). Since v1.3 it sees the
  names and ids (ISS-0421), so it no longer asks "which document?"; only the reply step can use the attached text.
- The app deletes a chat attachment's upload once the reply is done (`ChatAttachmentController.discard`), so a later
  message ("try again", "summarize it") cannot find the file: it has to be attached again or kept in Documents.

## 6. Tests

`tests/documents/test_uploads.py`, `test_chat_attachments.py`, `test_document_output_shapes.py`.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
| 2026-12-22 | 1.1 | ISS-0182: `POST /documents/uploads` reads the body with `request.stream()` and answers 413 as soon as the running total passes the cap (a chunked body has no Content-Length). Test: `tests/documents/test_uploads.py::test_chunked_body_over_the_cap_is_refused_while_reading` | Whole body was buffered before the size check |
| 2026-12-23 | 1.2 | A request with attached files never uses the planner's pre-written `chat.reply` answer (`TaskOrchestrator._reply`): the reply is composed, so the ATTACHED FILES block is read | ISS-0418: "Summarize the document" with a file attached got the planner's "none of my capabilities can read a document" sent as is (`orchestrator.chat_direct`, no model call), because the planner does not see attachments; the file was then discarded by the app. Test: `tests/orchestration/test_outcome_check.py::test_with_attached_files_the_planners_answer_is_not_used_and_the_reply_is_composed` (fails on the old code) |
| 2026-12-23 | 1.3 | The planner is told which files are attached: `planning/attachment_names.attachment_names_block` renders `- name (id doc_...)` per file (names cleaned of control characters, cut to 120 characters, `<<<`/`>>>` broken; an id that is not `doc_<hex>` is left out), shown by `goal_decomposition` v1.3.22 in an ATTACHED FILES data block with three rules (the goal's "this file" means them; read/summarize = a composed `chat.reply`; a tool step takes the id). The chat route adds the id to the request context. Without attachments the prompt is byte-identical to v1.3.21 | ISS-0421: with a file attached the planner still asked "Which document would you like me to summarize?" or listed uploads, since it did not know a file was attached. Tests: `tests/prompts/test_goal_decomposition_attachments.py` |
| 2026-12-23 | 1.4 | ISS-0444: uploads are streamed to a `.part` file and renamed into place (no whole-file buffer), with a per-user space quota (`uploads.max_bytes_per_user`) and concurrent-upload limit (`uploads.max_concurrent_per_user`); every request body is capped app-wide (`api.max_request_body_bytes`), file routes keep their own caps; edits respect the quota | Each upload was held whole in memory (25 MB) and only the file count was capped (200 x 25 MB per user); JSON bodies and transfer chunks sent without a Content-Length had no size limit at all. Tests: `tests/documents/test_upload_streaming_quota.py` |
| 2027-01-02 | 1.5 | Documents that PAI made are marked, with the chat they came from; `if_exists: number` | PAI-ORCH-047: files without a place go to Documents |

## 8. Deep audit 2026-12-11

Crafted file names were run through `DocumentUploads.upload` (45 names). Files on disk are always `doc_<16 hex>.bin|.json` under a hashed user directory, so `..`, `\`, absolute paths and a null byte can never reach a path (CONFIRMED safe). `clean_filename` removes control characters, so `a.exe\x00.txt` is stored as `a.exe.txt` and `a.txt\x00.exe` is refused as `.exe`.

Gaps (denylist, `BLOCKED_EXTENSIONS`): not refused and stored: `a.sh` followed by a zero-width space, `a.s<ZWSP>h`, an RLO character before the extension, a Cyrillic `е` in `.exе`, `.hta .reg .pif .vbe .wsf .msix .deb .rpm .appimage .run .js .py .php .html .svg`; a 400-character name loses its extension through the 200-character cut and gets the misleading error "give the file a name with an extension". Downloads are always attachments and files are never executed server-side, so severity is Low.

The upload route checks `Content-Length` only when present and numeric, then calls `await request.body()` (`api/routes/documents.py:153-156`): a chunked body with no length is read fully into memory before the 25 MB check in `DocumentUploads.upload` (any logged-in user; Medium DoS, by reading). `_docx_text` caps only `word/document.xml` at 64 MB (declared size), no regex or time bound; PDF reading (pypdf) has no page or time limit in `extract_pages`; `pypdf` is absent so it was not run.

## Change 2026-12-22 (low-severity batch)

ISS-0074: device id `server` (the index's pseudo device) is refused at registration. ISS-0186: upload names are NFKC-normalised, control/format characters dropped, and the blocked-extension list extended. Tests: `tests/security/test_device_enrollment.py`, `tests/documents/test_uploads.py`.
