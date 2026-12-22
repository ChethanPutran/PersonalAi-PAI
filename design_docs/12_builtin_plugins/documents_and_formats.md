# Documents: format registry and spreadsheet tools

## 1. Document Information

| Field | Value |
|---|---|
| Document ID | PAI-BIP-004 |
| Title | Document capabilities, the format registry, spreadsheet tools and structure summaries |
| Module | [12 Built-in plugins](README.md) |
| Status | Approved (as built) |
| Implementation status | Implemented. Reading only for xlsx/docx/pdf paths: `tests/documents/test_document_formats.py`, `test_spreadsheet_tools.py`, `test_ai_tools.py` were SKIPPED here (no `openpyxl`/`docx` installed); `test_document_output_shapes.py` passed |
| Created / Updated | 2026-12-11 / 2026-12-11 |
| Version | 1.0 |
| Related | [document_uploads_index_and_attachments](document_uploads_index_and_attachments.md), [document_ocr_and_ask](document_ocr_and_ask.md), [builtin_switching_and_text](builtin_switching_and_text.md) |
| Implementation references | `src/pai/documents/formats.py`, `sheet_write.py`, `tables.py`, `structure.py`, `tools.py`, `handlers.py`, `plugin.py` |

## 2. Problem

Let PAI create, read, edit and summarise the user's documents of many kinds on the server, with exact arithmetic for spreadsheets and
no way for a crafted file to execute anything.

## 3. Current implementation

**Capabilities** (`plugin.py:16-33`, plugin id `documents`; `BuiltinPlugin` id `document`): `document.search`, `list`, `create`, `read`,
`write`, `parse`, `extract_tables`, `query_table`, `summarize` (only when a model router exists), `index`, `unindex`, `ask`,
`generate_image|audio|video` (only when a generation service is configured), `ocr`. They act on the user's UPLOADED files (by `doc_id` or
file name); see [uploads and index](document_uploads_index_and_attachments.md). Only the generate caps and `ocr` (vision engine) ask first.

**Format registry** (`formats.py`): `format_for(ext)` returns a `Format` with `create/read/write/text/tables`. Every write returns NEW bytes
and never touches the file (the caller saves atomically, keeps `<id>.prev`, serialises edits). Spans are added per operation
(`_traced_format`: format, size, never content).

| Kind | Extensions | Read | Create | Edit |
|---|---|---|---|---|
| text | any text file (md, txt, json, yaml, xml, html, py ...); unknown extensions only if the bytes are text (`_looks_text`) | yes | yes (JSON validated) | append, replace, replace_text |
| table | csv, tsv, xlsx | sheets, columns, rows | yes | append rows |
| docx | docx | text, tables | light Markdown (`# `, `- `, tables) | append, replace, replace_text |
| pdf | pdf | text by pages | no (stated) | no |
| unsupported | pptx, ppt, doc, xls, images, archives, audio/video | metadata only | refused with a reason | no |

Limits: create 1 000 000 chars, read slice 20 000 chars, text file 16 MiB, a cell 500 chars, 20 sheets, 50 000 rows, 100 columns, zip
uncompressed size 200 MiB (checked before opening: zip-bomb guard).

**Safety rules in code**
- Cell text is never a formula: xlsx cells get `data_type = "s"` (`sheet_write.py:55-62`); csv cells starting `= + - @ TAB CR` get a leading
  `'` (`formats.py:219-227`). Numeric-looking text is converted to numbers first, so `-5` stays a number (I ran this: confirmed).
- xlsx is opened read-only with `data_only=True` (formulas are never evaluated); a workbook with charts/images/macros is refused for edit
  (`sheet_write._check_editable`); macro-enabled Office types are blocked outright.
- `BLOCKED_EXTENSIONS` = exe dll bat cmd com msi scr ps1 vbs jar apk dmg app lnk sh bash so dylib bin xlsm docm pptm xlsb
  (`formats.py:37-38`). Scripting-language files (`py`, `js`, `php`), `svg` and `html` are accepted as text documents.
- Totals use `Decimal` (`tables.py`): `document.query_table` filters/groups/sums/averages in code, reports unreadable cells in `skipped`;
  the model only words the result.

**Structure and summaries** (`structure.py`, `tools.py`): `read` with `structure=true` returns an outline plus sections (Markdown-like
headings, `[page N]` markers). `summarize` sends sections with their headings and, when the document does not fit one call,
summarises part by part (at most 8 parts plus one combine) through `text.summarize`'s guarded call ([text](builtin_switching_and_text.md)).
Spreadsheet summaries compute the figures first.

## 4. Status with evidence

Implemented. Run 2026-12-11: `tests/documents/test_document_output_shapes.py` and `test_uploads.py` passed; the formats/spreadsheet/AI-tool
tests skipped for missing `openpyxl`/`docx`. Direct run of `_csv_safe` and `CsvFormat.create` confirmed the csv prefixing; `check_creatable`
refused `exe`, `xlsm`, `sh` and allowed `py`, `js`, `php`, `svg`, `html`. xlsx escaping is confirmed by reading `sheet_write.py` only.

## 5. Known limitations

- Blocked list is narrow by design (Python, JS, PHP, SVG, HTML are stored). Downloads are always `attachment` with `nosniff`
  (`api/routes/documents.py:175-185`), so they are not rendered by the browser.
- `.pdf` is read only; PowerPoint cannot be created or read as text; `.doc`/`.xls` legacy types are unsupported.
- Docx text extraction for indexing (`uploads._docx_text`) is regex-based on `word/document.xml`, and `formats._docx_text` uses python-docx: two readers.
- The environment used for this audit lacked `openpyxl`, `python-docx` and Pillow although `pyproject.toml` lists them (needs `uv sync`);
  at runtime without them xlsx/docx operations raise a plain "needs the package" error (`sheet_write._openpyxl`).

## 6. Tests

`tests/documents/` : `test_document_formats.py`, `test_spreadsheet_tools.py`, `test_ai_tools.py` (skipped here), `test_document_output_shapes.py`.

## 7. Change history

| Date | Version | Change | Reason |
|---|---|---|---|
| 2026-12-11 | 1.0 | Initial document | Design docs system |

## 8. Deep audit 2026-12-11

Environment: `openpyxl`, `docx`, `PIL` and `pypdf` are NOT installed, so xlsx/docx/PDF/OCR behaviour below is by reading; CSV and the pure functions were run.

| Check | Result | Evidence |
|---|---|---|
| CSV formula injection (structured create/append) | Safe: `=HYPERLINK(...)`, `+1+1`, `-2+3`, `@SUM(A1)`, a tab-led cell all got a leading `'`; numeric `-5` stays a number | ran `CsvFormat().create` |
| CSV raw `content` path | **Not sanitised**: `a,b\n=cmd\|' /C calc'!A0,1` was written as is (`formats.py` `TextFormat.create`). Contradicts "text cells are never formulas (xlsx and csv)" for this path | ran |
| xlsx text cells | By reading: `_put` forces `data_type = "s"` after assigning, so a string that starts with `=` is stored as text. Not run | `sheet_write.py` `_put` |
| `to_number` (Decimal) | Wrong silently: `1,5` gives 15 and `$1,00` gives 100 (decimal comma; the docstring says it is "not guessed" but it is mis-read); `INV-1001` gives -1001; `12abc34` gives 1234; `+91 98765 43210` gives 919876543210; `0x1F` gives 1; Arabic-Indic `١٢٫٥` gives 125. These are summed instead of being counted in `skipped` | ran `to_number` |
| `to_number('1e400')` then sum | `decimal.InvalidOperation` escapes (`_money` quantize), not a `TableError` | ran; a plain error to the tool |
| csv field above 131072 characters | `csv.Error` escapes `read_workbook` uncaught (not `TableError`) | ran |
| 200 000-row csv | Capped at 50 000 rows with `truncated`, 0.1 s | ran |
| xlsx zip bomb | Declared uncompressed size summed and capped at 200 MB before opening (`tables.py:_read_xlsx`); CPU time on a 200 MB sheet is unbounded because rows are still iterated after the cap (`total += 1; continue`) | reading |

Severity: money-total errors are Medium (bug); raw-CSV formulas Low (the model or user wrote it, but a prompt-injected model could).

## 9. Change 2026-12-22 (ISS-0181)

`tables.to_number` is strict: only currency symbols/codes are stripped, thousands groups must be exactly three digits (`1,5` is no number, not 15), any other letter makes the cell text (`INV-1001`, `12abc34`), and an exponent longer than two digits or a cell over 64 characters is refused (`1e400` no longer reaches arithmetic). Non-numbers land in `skipped`. Test: `tests/documents/test_spreadsheet_tools.py::test_to_number`.

## Change 2026-12-22 (low-severity batch)

ISS-0183: raw CSV `content` (create, append, replace) is parsed and written through the formula-prefix rule; plain numbers stay numbers. Test: `tests/documents/test_document_formats.py`.
