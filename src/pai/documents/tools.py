"""The ``document.*`` tools: create, read, write, summarize ... any kind of file the format registry knows.

They work on the user's own documents kept in PAI (uploads), found by id or by file name. They never look at the file
type: ``pai.documents.formats.format_for(ext)`` does. Text in a document is untrusted DATA: results are returned as tool
output and never become instructions.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pai.common.extent import TRUNCATED, counted
from pai.documents import formats as F
from pai.documents import structure as S
from pai.documents import tables as T
from pai.documents.tables import TableError
from pai.documents.uploads import UploadError, clean_filename, extension_of, origin_of
from pai.orchestration.builtin_capabilities import BuiltinCapability
from pai.text.handlers import SUMMARY_SECONDS, summarize_long_text

PLAIN = (TableError, UploadError)
#: ``if_exists``: give the new document the first free name.
NUMBER_IT = "number"
#: Of a document, for a summary.
_SUMMARIZE_CHARS = 240_000
#: Of a document, for its sections.
_STRUCTURED_CHARS = 400_000
#: Said with every document PAI makes, so that the user hears where it is.
KEPT_IN_DOCUMENTS = (
    "Kept in the user's Documents in PAI (the Documents screen), where they can open or download it; "
    "PAI can also put it on one of their devices."
)


def _any_cut(sheets: Any) -> bool:  # Any: the sheets or tables of a reader, if the file has any
    """Whether a sheet or table has more rows than were returned."""
    return any(bool(sheet.get(TRUNCATED)) for sheet in sheets or ())


def _leaves_rows_out(sheet: T.Sheet, answer: dict[str, Any]) -> bool:
    """Whether a question about a table was answered with a part of its rows or groups."""
    shown, found = len(answer.get("rows") or ()), answer["matched_rows"]
    if "groups" in answer:
        shown, found = len(answer["groups"]), answer["group_count"]
    return sheet.truncated or shown < found


def build_tools(service: Any, *, llm: Any = None, guard: Any = None, timezone: str = "UTC") -> list[BuiltinCapability]:
    def _uploads() -> Any:
        if service.uploads is None:
            raise ValueError("Document storage is not set up on this server.")
        return service.uploads

    def _today() -> date:
        try:
            return datetime.now(ZoneInfo(timezone)).date()
        except Exception:  # noqa: BLE001 - unknown timezone name: fall back to UTC
            return datetime.utcnow().date()

    def _locate(params: dict[str, Any], user_id: str) -> tuple[dict[str, Any], Path]:
        try:
            found: tuple[dict[str, Any], Path] = _uploads().locate(user_id, params.get("doc_id"), params.get("name"))
            return found
        except UploadError as exc:
            raise ValueError(str(exc)) from None

    async def _run(fn: Callable[..., Any], *a: Any, **k: Any) -> Any:
        try:
            return await asyncio.to_thread(fn, *a, **k)
        except PLAIN as exc:
            raise ValueError(str(exc)) from None

    # ---------------------------------------------------------------------------------------------- list / create
    async def _list(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        docs = _uploads().list(user_id)
        limit = max(1, min(int(params.get("limit") or 100), 200))
        return {
            **counted(min(limit, len(docs)), len(docs)),
            "documents": [
                {
                    "id": d["id"],
                    "name": d["filename"],
                    "type": extension_of(d["filename"]),
                    "size": d["size"],
                    "uploaded_at": d["uploaded_at"],
                    "indexed": bool(d["indexed"]),
                    "status": d["status"],
                }
                for d in docs[:limit]
            ],
        }

    async def _create(params: dict[str, Any], *, user_id: str, task: Any = None, **_: Any) -> dict[str, Any]:
        name = clean_filename(str(params.get("name") or "").strip() or "document")
        if "." not in name.strip("."):
            name += ".xlsx" if params.get("columns") and not params.get("content") else ".docx"
        ext = extension_of(name)
        try:
            F.check_creatable(ext)
        except TableError as exc:
            raise ValueError(str(exc)) from None
        uploads = _uploads()
        if params.get("if_exists") == NUMBER_IT:
            name = uploads.free_name(user_id, name)
        if uploads.exists(user_id, name):
            raise ValueError(
                f"You already have a file called '{name}'. Add to it with document.write, or pick another name."
            )
        spec = {k: params.get(k) for k in ("content", "columns", "rows", "sheet", "title")}
        data = await _run(F.format_for(ext).create, spec, ext)
        try:
            rec = await uploads.upload(user_id, name, data, origin=origin_of(task))
        except UploadError as exc:
            raise ValueError(str(exc)) from None
        return {
            "id": rec["id"],
            "name": rec["filename"],
            "type": ext,
            "kind": F.format_for(ext).kind,
            "size": rec["size"],
            "note": f"{KEPT_IN_DOCUMENTS} Add to it later with document.write; read it with document.read.",
        }

    # ---------------------------------------------------------------------------------------------- read / parse
    async def _read(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        rec, path = _locate(params, user_id)
        fmt = F.format_for(rec["ext"])
        opts = {
            k: params.get(k) for k in ("offset", "max_chars", "sheet", "max_rows", "pages") if params.get(k) is not None
        }
        if params.get("structure") and fmt.kind == "text":
            return await _structured(rec, path, fmt, int(params.get("max_chars") or 12000))
        try:
            out = await asyncio.to_thread(fmt.read, path, rec["ext"], **opts)
        except TableError as exc:
            if fmt is F._GENERIC and "not text" in str(exc):  # an unknown binary type: say what it is, do not fail
                return {
                    "file": rec["filename"],
                    "kind": "binary",
                    "type": rec["ext"],
                    "size": rec["size"],
                    "note": f"There is no reader for .{rec['ext']} files. It is stored and can be downloaded."
                    + (
                        " Use document.ocr to read the text in this picture."
                        if rec["ext"] in ("png", "jpg", "jpeg", "webp", "gif", "tif", "tiff", "bmp")
                        else ""
                    ),
                }
            raise ValueError(str(exc)) from None
        cut = bool(out.get(TRUNCATED)) or _any_cut(out.get("sheets"))
        return {TRUNCATED: cut, "file": rec["filename"], "id": rec["id"], **{k: v for k, v in out.items() if k != TRUNCATED}}

    async def _structured(rec: dict[str, Any], path: Path, fmt: Any, budget: int) -> dict[str, Any]:
        """The document as sections (heading, level, page, text): what a model needs to reason about it, not one blob."""
        try:
            text = await asyncio.to_thread(fmt.text, path, rec["ext"], _STRUCTURED_CHARS)
        except TableError as exc:
            raise ValueError(str(exc)) from None
        sections = S.split_sections(text)
        budget = max(500, min(budget, 60_000))
        per = max(300, budget // max(len(sections), 1))
        shown, used = [], 0
        for s in sections:
            d = s.as_dict(per)
            if used + len(d["text"]) > budget:
                break
            shown.append(d)
            used += len(d["text"])
        return {
            TRUNCATED: len(shown) < len(sections) or any(d.get(TRUNCATED) for d in shown) or len(text) >= _STRUCTURED_CHARS,
            "file": rec["filename"],
            "id": rec["id"],
            "kind": "structured",
            "type": rec["ext"],
            "section_count": len(sections),
            "outline": S.outline(sections)[:200],
            "sections": shown,
            "sections_omitted": len(sections) - len(shown),
        }

    async def _parse(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        out = await _read({**params, "max_chars": 1500, "max_rows": 5}, user_id=user_id)
        out["preview_only"] = True
        return out

    async def _tables(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        rec, path = _locate(params, user_id)
        got = await _run(
            F.format_for(rec["ext"]).tables, path, rec["ext"], params.get("sheet"), params.get("max_rows") or 100
        )
        return {TRUNCATED: _any_cut(got), "file": rec["filename"], "tables": got}

    async def _sheet_of(params: dict[str, Any], user_id: str) -> tuple[dict[str, Any], Any, Any]:
        rec, path = _locate(params, user_id)
        if rec["ext"] not in ("xlsx", "csv", "tsv"):
            raise ValueError(f"{rec['filename']} is not a spreadsheet (xlsx or csv).")
        ext = "csv" if rec["ext"] == "tsv" else rec["ext"]
        try:
            sheets, _meta = await asyncio.to_thread(T.read_workbook, path, ext)
            return rec, T.pick_sheet(sheets, params.get("sheet")), sheets
        except TableError as exc:
            raise ValueError(str(exc)) from None

    async def _query(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        rec, sheet, _all = await _sheet_of(params, user_id)
        try:
            out = T.query(
                sheet,
                filters=params.get("filters"),
                group_by=params.get("group_by"),
                aggregate=params.get("aggregate"),
                sort=params.get("sort"),
                limit=int(params.get("limit") or 50),
                today=_today(),
            )
        except TableError as exc:
            raise ValueError(str(exc)) from None
        return {TRUNCATED: _leaves_rows_out(sheet, out), "file": rec["filename"], **out}

    # ---------------------------------------------------------------------------------------------- write
    async def _write(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        rec, _path = _locate(params, user_id)
        fmt = F.format_for(rec["ext"])
        op = {k: params.get(k) for k in ("mode", "content", "rows", "columns", "sheet", "find", "replace_with")}

        def change(path: Path) -> tuple[bytes, Any]:
            data, result = fmt.write(path, rec["ext"], op)
            return data, result

        try:
            out = await _uploads().edit(user_id, rec["id"], change)
        except PLAIN as exc:
            raise ValueError(str(exc)) from None
        return {
            "file": rec["filename"],
            "id": rec["id"],
            **out,
            "note": "The previous version is kept for one step back.",
        }

    # ---------------------------------------------------------------------------------------------- summarize
    async def _summarize(params: dict[str, Any], *, user_id: str, **_: Any) -> dict[str, Any]:
        rec, path = _locate(params, user_id)
        fmt = F.format_for(rec["ext"])
        instruction = str(params.get("instruction") or "").strip()
        if fmt.kind == "table":
            rec, sheet, sheets = await _sheet_of(params, user_id)
            facts = json.dumps(
                {
                    "file": rec["filename"],
                    "sheets": [s.name for s in sheets],
                    **T.profile(sheet),
                    "first_rows": [dict(zip(sheet.header, r, strict=False)) for r in sheet.rows[:5]],
                },
                default=str,
                ensure_ascii=False,
            )
            instruction = instruction or (
                "Summarize this spreadsheet: what it holds, the main figures and anything notable. "
                "The figures were computed exactly; quote them as given and do not recalculate."
            )
            return {"file": rec["filename"], **await summarize_long_text(llm, guard, facts, instruction)}
        try:
            text = await asyncio.to_thread(fmt.text, path, rec["ext"], _SUMMARIZE_CHARS)
        except TableError as exc:
            raise ValueError(str(exc)) from None
        if not text.strip():
            raise ValueError(f"{rec['filename']} has no text to summarize.")

        # sections with their headings go to the model; a long document is summarized part by part, then combined
        cut = len(text) >= _SUMMARIZE_CHARS
        summary = await summarize_long_text(llm, guard, text, instruction, is_part=cut)
        return {"file": rec["filename"], "parts": 1, **summary}

    # ---------------------------------------------------------------------------------------------- schemas
    def ref(extra: dict[str, Any] | None = None, required: Sequence[str] = ()) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "doc_id": {"type": "string", "description": "Id of one of the user's documents (from document.list)."},
                "name": {"type": "string", "description": "Or the document's file name, e.g. 'spending.xlsx'."},
                **(extra or {}),
            },
            "required": list(required),
        }

    row_schema = {
        "type": "array",
        "description": "Rows of a table, matched to the columns (at most the format's row limit).",
        "items": {
            "description": "A row: a list of values in column order, or an object {column: value}. "
            "Amounts as numbers, dates as YYYY-MM-DD."
        },
    }
    cols = {
        "type": "array",
        "items": {"type": "string"},
        "description": 'Column names, e.g. ["Date", "Category", "Description", "Amount"].',
    }
    sheet_pick = {
        "type": "string",
        "description": "Sheet to use in an Excel file (name, case ignored); default the first.",
    }
    types = ", ".join(F.supported_types())
    caps = [
        BuiltinCapability(
            "document.list",
            "List the user's documents kept in PAI (id, name, type, size, upload time, indexed). Use it to find "
            "the file the user means, then pass its id or name to the other document tools.",
            {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "description": "Most documents to list (1 to 200, default 100); `total` gives the full count.",
                    }
                },
            },
            _list,
        ),
        BuiltinCapability(
            "document.create",
            "Create a NEW document FILE (a name with an extension) and keep it with the user's documents; for \"a note\" use notes.create. The type comes from the file name: "
            ".xlsx or .csv (give `columns` and optional `rows`: e.g. a spending log), .docx (give `content`, light Markdown: '# ' headings, "
            "'- ' bullets, blank lines between paragraphs; optional `title`, and `columns`/`rows` for a table), or text of any kind "
            f"(.md, .txt, .json, .yaml, ...: give `content`). Supported: {types}. Fails if the name already exists (use document.write). "
            "PDFs and PowerPoint cannot be created yet.",
            {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "File name with extension, e.g. 'spending.xlsx' or 'plan.docx'.",
                    },
                    "content": {"type": "string", "description": "The text of the document."},
                    "title": {
                        "type": "string",
                        "description": "Word (.docx) only: a title heading at the top (cut to 200 characters).",
                    },
                    "columns": cols,
                    "rows": row_schema,
                    "sheet": {"type": "string", "description": "Sheet name for Excel (default Sheet1)."},
                    "if_exists": {
                        "type": "string",
                        "enum": ["refuse", NUMBER_IT],
                        "description": "When there is a document with this name: refuse (default), or number the new one: 'report (2).txt'.",
                    },
                },
                "required": ["name"],
            },
            _create,
        ),
        BuiltinCapability(
            "document.read",
            "Read a document of any supported kind. Text, Word and PDF return text (use offset/max_chars for the "
            "next part, pages like '1-3' for PDF); Excel and CSV return sheets with columns and rows. An unreadable type returns "
            "its name, size and a note. With structure=true a Word/PDF/text document comes back as an outline plus sections "
            "(heading, level, page, text): use that to reason about or summarize a long document.",
            ref(
                {
                    "structure": {
                        "type": "boolean",
                        "description": "Text, Word or PDF: return an outline plus sections instead of plain text.",
                    },
                    "offset": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Text, Word or PDF: character to start at (default 0); read on with the next part.",
                    },
                    "max_chars": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": F.MAX_READ_CHARS,
                        "description": "Most characters of text to return (default 6000, at most 20000).",
                    },
                    "sheet": sheet_pick,
                    "max_rows": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "description": "Excel or CSV: most rows to return (default 50, at most 500).",
                    },
                    "pages": {"type": "string", "description": "PDF only: pages to read, like '1-3' or '2,5'."},
                }
            ),
            _read,
        ),
        BuiltinCapability(
            "document.write",
            "Change an existing document. mode 'append' (default) adds to the end: `rows` for Excel/CSV (a new spending), `content` "
            "for text and Word (and `columns`+`rows` for a Word table); mode 'replace' replaces the whole text/Word content with `content`; mode "
            "'replace_text' changes every `find` to `replace_with` (text and Word). The earlier content is kept for one step back.",
            ref(
                {
                    "mode": {
                        "type": "string",
                        "enum": ["append", "replace", "replace_text"],
                        "default": "append",
                        "description": "append (default) adds at the end, replace swaps the whole text, replace_text "
                        "changes every `find`.",
                    },
                    "content": {
                        "type": "string",
                        "description": "Text to add (append) or the new whole text (replace); text and Word only.",
                    },
                    "rows": row_schema,
                    "columns": cols,
                    "sheet": {
                        "type": "string",
                        "description": "Excel only: the sheet to append rows to (name, case ignored); default the first.",
                    },
                    "find": {
                        "type": "string",
                        "description": "replace_text: the exact text to find (every occurrence).",
                    },
                    "replace_with": {"type": "string", "description": "replace_text: the text put in place of `find`."},
                }
            ),
            _write,
        ),
        BuiltinCapability(
            "document.parse",
            "A quick look at a document's structure: type, metadata, sheets and columns, page count, and a short preview.",
            ref(),
            _parse,
        ),
        BuiltinCapability(
            "document.extract_tables",
            "Get the tables of an Excel, CSV or Word document as rows and columns.",
            ref(
                {
                    "max_rows": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "description": "Most rows per table (default 100, at most 500).",
                    }
                }
            ),
            _tables,
        ),
        BuiltinCapability(
            "document.query_table",
            "Answer numeric questions about an Excel/CSV table EXACTLY (filter, group, sum, average, min, max, count). Use it "
            "for totals such as 'what did I spend this month, by category'; never add numbers yourself. A filter is {column, op, value}: op is eq, "
            "ne, gt, gte, lt, lte, contains, in, between or month (value 'this_month', 'last_month' or 'YYYY-MM' on a date column). aggregate items "
            "are {column, fn} with fn sum, avg, min, max or count. Rows whose cell is not a number or date are counted in `skipped` and left out.",
            ref(
                {
                    "filters": {
                        "type": "array",
                        "description": "Conditions every counted row must meet, each {column, op, value}; none = all rows.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "column": {"type": "string"},
                                "op": {"type": "string", "enum": sorted(T.OPS)},
                                "value": {},
                            },
                            "required": ["column", "op"],
                        },
                    },
                    "group_by": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Columns to group the matching rows by; each group reports its row count.",
                    },
                    "aggregate": {
                        "type": "array",
                        "description": "Figures per group (or for all rows), each {column, fn}; fn defaults to sum.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "column": {"type": "string"},
                                "fn": {"type": "string", "enum": sorted(T.FUNCS)},
                            },
                        },
                    },
                    "sort": {
                        "type": "string",
                        "description": "Column or aggregate label to sort groups by; prefix '-' for descending.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 200,
                        "description": "Most rows or groups to return (default 50, at most 200).",
                    },
                    "sheet": sheet_pick,
                }
            ),
            _query,
        ),
    ]
    if llm is not None:
        caps.append(
            BuiltinCapability(
                "document.summarize",
                "Summarize a document of any readable kind. For Excel/CSV the figures (totals, ranges, "
                "top values) are computed exactly first and then described.",
                ref(
                    {
                        "instruction": {
                            "type": "string",
                            "description": "What to focus on (default: a concise summary).",
                        },
                        "sheet": sheet_pick,
                    }
                ),
                _summarize,
                timeout_seconds=SUMMARY_SECONDS,
            )
        )
    return caps
