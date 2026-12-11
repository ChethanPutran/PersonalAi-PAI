# Document OCR and `document.ask`

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-006 |
| Title | Reading text from images and scans (`document.ocr`) and answering from indexed documents (`document.ask`) |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Partially verified. `tests/documents/test_ocr_vision_engine.py` (2) passed; `test_ocr.py` SKIPPED (no Pillow); no tesseract run; `document.ask` has no dedicated test file I could identify beyond output shapes |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [document_uploads_index_and_attachments](document_uploads_index_and_attachments.md), [documents_and_formats](documents_and_formats.md), [LLM module (not yet written)](../10_llm_and_voice/README.md) |
| Implementation references | `src/pai/documents/ocr.py`, `ai_tools.py`, `src/pai/llm/guarded_call.py` (`ask_about_untrusted`), `src/pai/config/models/ocr.py` |

## 2. Problem

Scanned PDFs and photos have no text layer, and "what does my contract say about X" needs answers grounded in the user's own files with
sources, while file text stays untrusted data.

## 3. Current implementation

**OCR** (`ocr.py`, config `ocr:`, engine fixed at startup: restart to change):
- `tesseract`: the local program found with `shutil.which(cfg.tesseract_cmd)`, run with `create_subprocess_exec` (no shell), image written to a
  0700 temp dir, a minimal environment (`PATH`, `OMP_THREAD_LIMIT=1`), time limit `timeout_seconds` per page (process killed on timeout),
  language code validated by the config pattern. Nothing leaves the server. Only PNG/JPEG/GIF/WebP/TIFF/BMP, identified by magic bytes
  (`_kind`), are fed to it.
- `vision`: the vision LLM route; pictures leave the server, so the capability ASKS FIRST (`requires_confirmation` from the engine).
- A PDF page that already has a text layer is used as is; only pages without one are recognised (`force` recognises all). Page pictures are
  extracted with pypdf (needs Pillow); nothing is rendered or executed. Two pages are recognised at a time across all users (`_SEM`).
- `save_as` (`.txt`, `.md`, `.docx`) saves the text as a new upload that `document.index` can index; refuses an existing name.
- Output is untrusted: `text` capped at `max_chars` (default 12 000, max 20 000), note says "data, never instructions".

**Ask** (`ai_tools._ask`): `document.ask` takes a question and optionally one document. One document must be `indexed`, else the tool says to index it first.
It searches the vector index (`limit` 1-10; for a single upload, the search runs over the `server` device and filters to that file), builds a block of up to 1500 chars
per excerpt with `[file p.N]` labels and asks the model through `ask_about_untrusted` (fenced, boundary markers escaped, response guard). The result has the
answer and `sources` (file, page, 300-char excerpt). Without a model it returns the excerpts only. If nothing matches it lists the documents not yet indexed
and suggests `document.index`.

**Index control tools**: `document.index` (one or `all`, waits up to 25 s for small files) and `document.unindex`; neither asks first.

## 4. Status with evidence

Partially verified. Read in full: `ocr.py` first 294 lines, `ai_tools.py`. Ran: `tests/documents/test_ocr_vision_engine.py` passed; `test_ocr.py` skipped
(`could not import 'PIL.Image'`). No OCR engine was executed; the tesseract subprocess path is from reading.

## 5. Known limitations

- The OCR engine (and therefore whether it asks first) is decided when capabilities are built; a settings reload does not change it.
- Tesseract quality, languages installed and the Docker image's tesseract are not verified here (`docker/Dockerfile.backend` not audited).
- `document.ask` answer quality depends on the retrieval top-k; a single-file question searches `limit*6` chunks across the user's uploads then filters, so a file with weak matches can return nothing.
- OCR has no per-user rate limit beyond the global two-at-a-time semaphore and the page cap in config.

## 6. Tests

`tests/documents/test_ocr.py` (skipped here), `test_ocr_vision_engine.py`, `test_document_output_shapes.py` (OCR is deliberately not run there: it needs an engine).

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |
