"""One handler per kind of file, behind four verbs: ``create``, ``read``, ``write`` and ``text`` (plain text for summaries).

The document tools (``document.create/read/write/summarize``) never look at the file type: they ask ``format_for(ext)``.
To support a new type, add a ``Format`` subclass and register its extensions; nothing else changes.

Kinds:  ``text`` (read as text, written as text), ``table`` (rows and columns), ``binary`` (stored and downloadable, never
read as text). Supported today: plain text of ANY extension (txt, md, json, yaml, xml, html, py, ... checked to really be
text), csv/tsv, xlsx, docx, and pdf (read only: PDF needs fonts to be created faithfully, so a Word file is the way to make
one). Known-but-unsupported types (pptx, images, archives ...) say so plainly instead of pretending.

Safety: every ``write`` returns new bytes and never touches the file (the caller saves atomically, keeps the previous
version, serializes edits); text cells are never formulas (xlsx and csv); a document that came from outside is only ever
read as data; sizes and counts are capped.
"""

from __future__ import annotations

import csv
import functools
import io
import json
import re
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pai.documents import sheet_write as W
from pai.documents import tables as T
from pai.documents.tables import TableError
from pai_trace.tracer import get_tracer

MAX_CREATE_CHARS = 1_000_000
MAX_READ_CHARS = 20_000
MAX_TEXT_FILE_BYTES = 16 * 1024 * 1024
MAX_EDIT_BYTES = W.MAX_EDIT_BYTES

#: Never created, stored or listed as documents: programs and scripts that run when opened.
BLOCKED_EXTENSIONS = frozenset(
    {
        "exe",
        "dll",
        "bat",
        "cmd",
        "com",
        "msi",
        "scr",
        "ps1",
        "vbs",
        "jar",
        "apk",
        "dmg",
        "app",
        "lnk",
        "sh",
        "bash",
        "so",
        "dylib",
        "bin",
        "xlsm",
        "docm",
        "pptm",
        "xlsb",
        "hta",
        "reg",
        "deb",
        "rpm",
        "pkg",
        "msp",
        "msc",
        "cpl",
        "pif",
        "jse",
        "vbe",
        "wsf",
        "wsh",
        "ps1xml",
        "psm1",
        "gadget",
        "appimage",
        "dotm",
        "potm",
        "ppam",
        "xlam",
        "sldm",
    }
)
#: Real formats we cannot make from text. The message says what to do instead.
UNSUPPORTED_CREATE = {
    "pptx": "PowerPoint files cannot be created or edited yet. Create a Word (.docx) or Markdown (.md) document instead.",
    "ppt": "PowerPoint files cannot be created or edited yet.",
    "doc": "Old .doc files cannot be created; use .docx.",
    "xls": "Old .xls files cannot be created; use .xlsx.",
    "pdf": "PDF files can be read and summarized but not created or edited here: "
    "PDFs need embedded fonts to look right. Create a Word (.docx) document instead.",
    "png": "Images cannot be created from text.",
    "jpg": "Images cannot be created from text.",
    "jpeg": "Images cannot be created from text.",
    "gif": "Images cannot be created from text.",
    "webp": "Images cannot be created from text.",
    "zip": "Archives cannot be created here.",
    "gz": "Archives cannot be created here.",
    "tar": "Archives cannot be created here.",
    "7z": "Archives cannot be created here.",
    "mp3": "Audio and video cannot be created from text.",
    "mp4": "Audio and video cannot be created from text.",
    "wav": "Audio and video cannot be created from text.",
}
TEXT_EXTENSIONS = frozenset(
    {"txt", "md", "markdown", "log", "rst", "json", "yaml", "yml", "toml", "ini", "cfg", "xml", "html", "htm", "tex"}
)


def _check_zip(path: Path) -> list[str]:
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > T.MAX_UNCOMPRESSED_BYTES:
                raise TableError("this file is too large to open safely")
            return z.namelist()
    except zipfile.BadZipFile:
        raise TableError("this is not a valid file of its type (it is damaged or renamed)") from None


def _slice(text: str, offset: int, max_chars: int) -> dict[str, Any]:
    offset = max(0, int(offset or 0))
    max_chars = max(1, min(int(max_chars or 6000), MAX_READ_CHARS))
    part = text[offset : offset + max_chars]
    return {
        "text": part,
        "offset": offset,
        "returned": len(part),
        "total_chars": len(text),
        "truncated": offset + len(part) < len(text),
    }


def _looks_text(data: bytes) -> bool:
    head = data[:8192]
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as exc:
        return exc.start >= len(head) - 3  # a multi-byte character cut by the 8 KB window is fine
    return True


def _decode(path: Path) -> str:
    with open(path, "rb") as fh:
        data = fh.read(MAX_TEXT_FILE_BYTES + 1)
    if len(data) > MAX_TEXT_FILE_BYTES:
        raise TableError("this file is too large to read as text")
    return data.decode("utf-8-sig", "replace")


def _content(spec: dict[str, Any], ext: str) -> str:
    c = spec.get("content")
    if c is None:
        return ""
    if not isinstance(c, str):
        if ext == "json":
            c = json.dumps(c, ensure_ascii=False, indent=2)
        else:
            raise TableError("`content` must be text.")
    if len(c) > MAX_CREATE_CHARS:
        raise TableError(f"The content is too long (limit {MAX_CREATE_CHARS} characters).")
    return c.replace("\r\n", "\n")


def _traced_format(cls: type, op: str, fn: Callable[..., Any]) -> Callable[..., Any]:
    """A span per read/write/create/text/tables on a document: format, file size, time. Never the content."""

    @functools.wraps(fn)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        attrs: dict[str, Any] = {"format": type(self).__name__, "operation": op}
        target = args[0] if args and isinstance(args[0], Path) else None
        if target is not None:
            try:
                attrs["size_bytes"] = target.stat().st_size
            except OSError:
                pass
        with get_tracer().span(f"document.format_{op}", **attrs):
            return fn(self, *args, **kwargs)

    marked: Any = wrapper
    marked._traced = True
    return wrapper


class Format:
    name = "?"
    kind = "binary"

    def __init_subclass__(cls, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        for op in ("read", "write", "create", "text", "tables"):
            fn = cls.__dict__.get(op)
            if fn is not None and not getattr(fn, "_traced", False):
                setattr(cls, op, _traced_format(cls, op, fn))

    def create(self, spec: dict[str, Any], ext: str) -> bytes:
        raise TableError(f"'.{ext}' files cannot be created here.")

    def read(self, path: Path, ext: str, **opt: Any) -> dict[str, Any]:
        raise NotImplementedError

    def write(self, path: Path, ext: str, op: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        raise TableError(f"'.{ext}' files cannot be edited here.")

    def text(self, path: Path, ext: str, max_chars: int = 30_000) -> str:
        raise TableError(f"'.{ext}' files cannot be read as text.")

    def tables(self, path: Path, ext: str, sheet: str | None, max_rows: int) -> list[dict[str, Any]]:
        raise TableError(f"Tables can be read from Excel, CSV and Word files; this is a .{ext} file.")


# ------------------------------------------------------------------------------------------------------------- text


class TextFormat(Format):
    """Any file that is text: Markdown, JSON, YAML, logs ... A type we do not know is accepted only if it really is text."""

    name, kind = "text", "text"

    def __init__(self, trusted: bool = True) -> None:
        self.trusted = trusted  # False: an extension we do not know, so the bytes are checked

    def _load(self, path: Path, ext: str) -> str:
        if not self.trusted:
            with open(path, "rb") as fh:
                if not _looks_text(fh.read(8192)):
                    raise TableError(
                        f"This .{ext} file is not text, so it cannot be read here (it can still be downloaded)."
                    )
        return _decode(path)

    def create(self, spec: dict[str, Any], ext: str) -> bytes:
        if spec.get("columns") or spec.get("rows"):
            raise TableError(
                f"Rows and columns go into an Excel (.xlsx) or CSV file; for a .{ext} file give `content` as text."
            )
        text = _content(spec, ext)
        if ext == "json" and text.strip():
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                raise TableError(f"That is not valid JSON ({exc.msg}).") from None
        return (text if text.endswith("\n") or not text else text + "\n").encode("utf-8") or b"\n"

    def read(self, path: Path, ext: str, *, offset: int = 0, max_chars: int = 6000, **_: Any) -> dict[str, Any]:
        text = self._load(path, ext)
        return {"kind": "text", "type": ext, **_slice(text, offset, max_chars)}

    def text(self, path: Path, ext: str, max_chars: int = 30_000) -> str:
        return self._load(path, ext)[:max_chars]

    def write(self, path: Path, ext: str, op: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        text = self._load(path, ext)
        mode = op.get("mode") or "append"
        if mode == "append":
            add = _content(op, ext)
            if not add:
                raise TableError("There is nothing to add: give `content`.")
            new = (
                (text if not text or text.endswith("\n") else text + "\n") + add + ("" if add.endswith("\n") else "\n")
            )
            result: dict[str, Any] = {"added_chars": len(add)}
        elif mode == "replace":
            new = _content(op, ext)
            if not new:
                raise TableError("Give the new `content` to replace the file with.")
            result = {"replaced": True}
        elif mode == "replace_text":
            find, repl = op.get("find"), op.get("replace_with")
            if not isinstance(find, str) or not find or not isinstance(repl, str):
                raise TableError("replace_text needs `find` and `replace_with` (both text).")
            n = text.count(find)
            if not n:
                raise TableError("That text was not found in the file, so nothing was changed.")
            new, result = text.replace(find, repl), {"replacements": n}
        else:
            raise TableError("mode must be append, replace or replace_text.")
        if len(new) > MAX_CREATE_CHARS * 10:
            raise TableError("The file would become too large.")
        if ext == "json" and new.strip():
            try:
                json.loads(new)
            except json.JSONDecodeError as exc:
                raise TableError(
                    f"The change would make this JSON file invalid ({exc.msg}), so nothing was changed."
                ) from None
        return new.encode("utf-8"), {"mode": mode, "chars": len(new), **result}


# -------------------------------------------------------------------------------------------------------- csv / tsv


def _csv_safe(v: Any) -> Any:
    """A CSV cell. Text that Excel would run as a formula (starts with = + - @) gets a leading single quote, the standard
    mitigation, so opening the file can never execute anything. Numbers and dates are written plainly."""
    v = W.clean_value(v)
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


_PLAIN_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")


def _csv_raw_safe(text: str, delimiter: str) -> str:
    """Raw CSV text written as is could carry ``=cmd|...`` cells. Parse it and write every cell through the formula
    rule (a plain number such as -5 stays a number); text that is not parseable CSV is left for the caller's own checks."""
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    except csv.Error:
        raise TableError("That is not valid CSV text.") from None
    out = io.StringIO()
    w = csv.writer(out, delimiter=delimiter, lineterminator="\n")
    for row in rows:
        w.writerow([c if _PLAIN_NUMBER.match(c) else _csv_safe(c) for c in row])
    return out.getvalue()


class CsvFormat(TextFormat):
    name, kind = "csv", "table"

    def _delimiter(self, ext: str, sample: str = "") -> str:
        if ext == "tsv":
            return "\t"
        try:
            return csv.Sniffer().sniff(sample[:4096], delimiters=",;\t|").delimiter if sample.strip() else ","
        except csv.Error:
            return ","

    def create(self, spec: dict[str, Any], ext: str) -> bytes:
        if spec.get("columns"):
            header = W._header(spec["columns"])
            rows = spec.get("rows") or []
            if len(rows) > W.MAX_ROWS_PER_CALL:
                raise TableError(f"At most {W.MAX_ROWS_PER_CALL} rows at a time.")
            out = io.StringIO()
            w = csv.writer(out, delimiter=self._delimiter(ext), lineterminator="\n")
            w.writerow([_csv_safe(h) for h in header])
            for r in rows:
                w.writerow([_csv_safe(v) for v in W._row_values(r, header)])
            return out.getvalue().encode("utf-8")
        content = spec.get("content")
        if isinstance(content, str) and content:
            spec = {**spec, "content": _csv_raw_safe(content.replace("\r\n", "\n"), self._delimiter(ext, content))}
        return super().create(spec, ext)  # raw CSV text, formula cells defused

    def read(self, path: Path, ext: str, *, sheet: str | None = None, max_rows: int = 50, **_: Any) -> dict[str, Any]:
        sheets, meta = T.read_workbook(path, "csv")
        return _table_read(sheets, meta, sheet, max_rows, ext)

    def text(self, path: Path, ext: str, max_chars: int = 30_000) -> str:
        sheets, _ = T.read_workbook(path, "csv")
        return T.sheet_as_text(sheets, 500)[:max_chars]

    def tables(self, path: Path, ext: str, sheet: str | None, max_rows: int) -> list[dict[str, Any]]:
        return _tables_of(T.read_workbook(path, "csv")[0], sheet, max_rows)

    def write(self, path: Path, ext: str, op: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        if op.get("rows") is None:
            content = op.get("content")
            if isinstance(content, str) and content and (op.get("mode") or "append") in ("append", "replace"):
                op = {**op, "content": _csv_raw_safe(content.replace("\r\n", "\n"), self._delimiter(ext, content))}
            return super().write(path, ext, op)
        text = _decode(path)
        rows = op["rows"]
        if not isinstance(rows, list) or not rows:
            raise TableError("There are no rows to add.")
        if len(rows) > W.MAX_ROWS_PER_CALL:
            raise TableError(f"At most {W.MAX_ROWS_PER_CALL} rows at a time.")
        delim = self._delimiter(ext, text)
        header = next(csv.reader(io.StringIO(text), delimiter=delim), [])
        header = [h.strip() for h in header]
        if not header:
            raise TableError("The file has no header row to match the new rows to.")
        out = io.StringIO()
        w = csv.writer(out, delimiter=delim, lineterminator="\n")
        for r in rows:
            w.writerow([_csv_safe(v) for v in W._row_values(r, header)])
        new = (text if not text or text.endswith("\n") else text + "\n") + out.getvalue()
        return new.encode("utf-8"), {"mode": "append", "added": len(rows), "total_rows": new.count("\n") - 1}


def _table_read(sheets: list[Any], meta: Any, sheet: str | None, max_rows: int | None, ext: str) -> dict[str, Any]:
    chosen = [T.pick_sheet(sheets, sheet)] if sheet else sheets
    n = max(1, min(int(max_rows or 50), 500))
    return {
        "kind": "table",
        "type": ext,
        "metadata": meta,
        "sheets": [
            {
                "name": s.name,
                "columns": s.header,
                "row_count": len(s.rows),
                "rows": s.rows[:n],
                "truncated": s.truncated or len(s.rows) > n,
                "notes": s.notes,
            }
            for s in chosen
        ],
    }


def _tables_of(sheets: list[Any], sheet: str | None, max_rows: int | None) -> list[dict[str, Any]]:
    chosen = [T.pick_sheet(sheets, sheet)] if sheet else sheets
    n = max(1, min(int(max_rows or 100), 500))
    return [
        {
            "sheet": s.name,
            "columns": s.header,
            "row_count": len(s.rows),
            "rows": s.rows[:n],
            "truncated": s.truncated or len(s.rows) > n,
        }
        for s in chosen
    ]


# ---------------------------------------------------------------------------------------------------------- xlsx


class XlsxFormat(Format):
    name, kind = "xlsx", "table"

    def create(self, spec: dict[str, Any], ext: str) -> bytes:
        if not spec.get("columns"):
            raise TableError(
                "An Excel file needs `columns` (and optionally `rows`), for example "
                'columns ["Date", "Category", "Amount"].'
            )
        return W.new_workbook(spec["columns"], spec.get("rows") or [], str(spec.get("sheet") or "Sheet1"))[0]

    def read(self, path: Path, ext: str, *, sheet: str | None = None, max_rows: int = 50, **_: Any) -> dict[str, Any]:
        sheets, meta = T.read_workbook(path, "xlsx")
        return _table_read(sheets, meta, sheet, max_rows, ext)

    def text(self, path: Path, ext: str, max_chars: int = 30_000) -> str:
        return T.sheet_as_text(T.read_workbook(path, "xlsx")[0], 500)[:max_chars]

    def tables(self, path: Path, ext: str, sheet: str | None, max_rows: int) -> list[dict[str, Any]]:
        return _tables_of(T.read_workbook(path, "xlsx")[0], sheet, max_rows)

    def write(self, path: Path, ext: str, op: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        if op.get("rows") is None:
            raise TableError("Rows can be added to an Excel file: give `rows` (a list of rows).")
        if (op.get("mode") or "append") != "append":
            raise TableError("Excel files take new rows (mode 'append').")
        data, added, total, sheet = W.append_rows(path, op["rows"], op.get("sheet"))
        return data, {"mode": "append", "added": added, "total_rows": total, "sheet": sheet}


# ---------------------------------------------------------------------------------------------------------- docx

_BULLET = re.compile(r"^\s*[-*•]\s+(.*)$")
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")


def _word() -> Any:
    try:
        import docx

        return docx
    except ImportError:
        raise TableError("Word files need the 'python-docx' package on the server (uv add python-docx)") from None


def _add_blocks(doc: Any, content: str) -> int:
    """Light Markdown: '# ' headings, '- ' bullets, '1. ' numbers; blank lines split paragraphs. Returns blocks added."""
    n = 0
    para: list[str] = []

    def flush() -> None:
        nonlocal n, para
        if para:
            doc.add_paragraph(" ".join(s.strip() for s in para))
            n += 1
            para = []

    for line in content.split("\n"):
        h, b, num = _HEADING.match(line), _BULLET.match(line), _NUMBERED.match(line)
        if not line.strip():
            flush()
        elif h:
            flush()
            doc.add_heading(h.group(2).strip(), level=len(h.group(1)))
            n += 1
        elif b:
            flush()
            doc.add_paragraph(b.group(1).strip(), style="List Bullet")
            n += 1
        elif num:
            flush()
            doc.add_paragraph(num.group(1).strip(), style="List Number")
            n += 1
        else:
            para.append(line)
    flush()
    return n


def _add_table(doc: Any, columns: Any, rows: Any) -> None:
    header = W._header(columns)
    rows = rows or []
    if len(rows) > W.MAX_ROWS_PER_CALL:
        raise TableError(f"At most {W.MAX_ROWS_PER_CALL} rows at a time.")
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    for i, h in enumerate(header):
        t.rows[0].cells[i].text = h
        for r in t.rows[0].cells[i].paragraphs[0].runs:
            r.bold = True
    for row in rows:
        cells = t.add_row().cells
        for i, v in enumerate(W._row_values(row, header)):
            v = W.clean_value(v)
            cells[i].text = "" if v is None else (v.isoformat() if hasattr(v, "isoformat") else str(v))


def _docx_text(doc: Any) -> tuple[str, int, int]:
    lines: list[str] = []
    body = doc.element.body
    paragraphs = {p._p: p for p in doc.paragraphs}
    tables = {t._tbl: t for t in doc.tables}
    for child in body.iterchildren():
        if child in paragraphs:
            p = paragraphs[child]
            style = (p.style.name or "") if p.style is not None else ""
            txt = p.text
            if not txt.strip():
                lines.append("")
            elif style == "Title":
                lines.append("# " + txt)
            elif style.startswith("Heading"):
                lvl = style.replace("Heading", "").strip()
                lines.append("#" * (int(lvl) if lvl.isdigit() else 1) + " " + txt)
            elif style == "List Bullet":
                lines.append("- " + txt)
            elif style == "List Number":
                lines.append("1. " + txt)
            else:
                lines.append(txt)
        elif child in tables:
            for row in tables[child].rows:
                lines.append(" | ".join(c.text.replace("\n", " ") for c in row.cells))
    return "\n".join(lines).strip(), len(doc.paragraphs), len(doc.tables)


class DocxFormat(Format):
    name, kind = "docx", "text"

    def _open(self, path: Path, editing: bool = False) -> Any:
        import os

        names = _check_zip(path)
        if editing and os.path.getsize(path) > MAX_EDIT_BYTES:
            raise TableError("This document is too large to edit here.")
        if "word/document.xml" not in names:
            raise TableError("this is not a valid Word (.docx) file")
        try:
            with open(path, "rb") as fh:
                return _word().Document(io.BytesIO(fh.read()))
        except TableError:
            raise
        except Exception as exc:  # noqa: BLE001 - third-party parser, reported as TableError
            raise TableError(f"could not open this Word file ({type(exc).__name__})") from None

    @staticmethod
    def _bytes(doc: Any) -> bytes:
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()

    def create(self, spec: dict[str, Any], ext: str) -> bytes:
        doc = _word().Document()
        content = _content(spec, ext)
        if spec.get("title"):
            doc.add_heading(str(spec["title"])[:200], level=0)
        if content:
            _add_blocks(doc, content)
        if spec.get("columns"):
            _add_table(doc, spec["columns"], spec.get("rows"))
        return self._bytes(doc)

    def read(self, path: Path, ext: str, *, offset: int = 0, max_chars: int = 6000, **_: Any) -> dict[str, Any]:
        doc = self._open(path)
        text, paragraphs, tables = _docx_text(doc)
        p = doc.core_properties
        meta = {
            k: (v.isoformat() if hasattr(v, "isoformat") else v)
            for k, v in {"title": p.title, "author": p.author, "created": p.created, "modified": p.modified}.items()
            if v
        }
        return {
            "kind": "text",
            "type": "docx",
            "metadata": meta,
            "paragraphs": paragraphs,
            "tables": tables,
            **_slice(text, offset, max_chars),
        }

    def text(self, path: Path, ext: str, max_chars: int = 30_000) -> str:
        return _docx_text(self._open(path))[0][:max_chars]

    def tables(self, path: Path, ext: str, sheet: str | None, max_rows: int) -> list[dict[str, Any]]:
        doc = self._open(path)
        n = max(1, min(int(max_rows or 100), 500))
        out = []
        for i, t in enumerate(doc.tables, 1):
            rows = [[c.text.strip() for c in r.cells] for r in t.rows]
            if rows:
                out.append(
                    {
                        "sheet": f"Table {i}",
                        "columns": rows[0],
                        "row_count": len(rows) - 1,
                        "rows": rows[1:][:n],
                        "truncated": len(rows) - 1 > n,
                    }
                )
        return out

    def write(self, path: Path, ext: str, op: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
        doc = self._open(path, editing=True)
        mode = op.get("mode") or "append"
        if mode == "append":
            added = _add_blocks(doc, _content(op, ext)) if op.get("content") else 0
            if op.get("columns") or (op.get("rows") and op.get("columns")):
                _add_table(doc, op.get("columns"), op.get("rows"))
                added += 1
            elif op.get("rows"):
                raise TableError("To add a table to a Word file give `columns` as well as `rows`.")
            if not added:
                raise TableError("There is nothing to add: give `content` (text) or `columns` and `rows` (a table).")
            result: dict[str, Any] = {"blocks_added": added}
        elif mode == "replace":
            content = _content(op, ext)
            if not content and not op.get("columns"):
                raise TableError("Give the new `content` to replace the document with.")
            body = doc.element.body
            for child in list(body.iterchildren()):
                if not child.tag.endswith("}sectPr"):
                    body.remove(child)
            if content:
                _add_blocks(doc, content)
            if op.get("columns"):
                _add_table(doc, op["columns"], op.get("rows"))
            result = {"replaced": True}
        elif mode == "replace_text":
            find, repl = op.get("find"), op.get("replace_with")
            if not isinstance(find, str) or not find or not isinstance(repl, str):
                raise TableError("replace_text needs `find` and `replace_with` (both text).")
            n = 0
            paras = list(doc.paragraphs) + [
                p for t in doc.tables for row in t.rows for c in row.cells for p in c.paragraphs
            ]
            for p in paras:
                if find in p.text:
                    n += p.text.count(find)
                    new = p.text.replace(find, repl)
                    runs = p.runs
                    if runs:  # keep the first run's look; the paragraph's other runs fold into it
                        runs[0].text = new
                        for r in runs[1:]:
                            r.text = ""
                    else:
                        p.add_run(new)
            if not n:
                raise TableError("That text was not found in the document, so nothing was changed.")
            result = {"replacements": n}
        else:
            raise TableError("mode must be append, replace or replace_text.")
        return self._bytes(doc), {"mode": mode, **result}


# ----------------------------------------------------------------------------------------------------------- pdf


def _page_range(spec: Any, total: int) -> list[int]:
    if not spec:
        return list(range(total))
    out: list[int] = []
    for part in str(spec).split(","):
        m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+))?\s*", part)
        if not m:
            raise TableError("pages looks like '1-3' or '2,5'.")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out += [p - 1 for p in range(a, min(b, total) + 1) if p >= 1]
    return out


class PdfFormat(Format):
    name, kind = "pdf", "text"

    def _reader(self, path: Path) -> Any:
        try:
            from pypdf import PdfReader
        except ImportError:
            raise TableError("PDF files need the 'pypdf' package on the server (uv add pypdf)") from None
        try:
            r = PdfReader(str(path))
            if r.is_encrypted:
                raise TableError("this PDF is password protected")
            return r
        except TableError:
            raise
        except Exception as exc:  # noqa: BLE001 - third-party parser, reported as TableError
            raise TableError(f"could not read this PDF ({type(exc).__name__})") from None

    def _gather(self, path: Path, pages: Any, need: int) -> tuple[str, int, dict[str, Any]]:
        r = self._reader(path)
        total = len(r.pages)
        parts: list[str] = []
        size = 0
        for i in _page_range(pages, total)[:1000]:
            try:
                t = (r.pages[i].extract_text() or "").strip()
            except Exception:  # noqa: BLE001 - one unreadable page must not stop the rest
                t = ""
            parts.append(f"[page {i + 1}]\n{t}" if t else f"[page {i + 1}]")
            size += len(parts[-1])
            if size >= need:
                break
        md = r.metadata or {}
        meta = {k: str(v) for k, v in {"title": md.get("/Title"), "author": md.get("/Author")}.items() if v}
        return "\n\n".join(parts), total, meta

    def read(
        self, path: Path, ext: str, *, offset: int = 0, max_chars: int = 6000, pages: Any = None, **_: Any
    ) -> dict[str, Any]:
        text, total, meta = self._gather(path, pages, int(offset or 0) + min(int(max_chars or 6000), MAX_READ_CHARS))
        out = _slice(text, offset, max_chars)
        if not text.replace("[page", "").strip("0123456789] \n"):
            out["note"] = "No text was found. This may be a scanned document (use document.ocr to read it)."
        return {"kind": "text", "type": "pdf", "metadata": meta, "pages": total, **out}

    def text(self, path: Path, ext: str, max_chars: int = 30_000) -> str:
        return self._gather(path, None, max_chars)[0][:max_chars]


# ------------------------------------------------------------------------------------------------------- registry

_TEXT, _GENERIC = TextFormat(trusted=True), TextFormat(trusted=False)
_REGISTRY: dict[str, Format] = {
    **{e: _TEXT for e in TEXT_EXTENSIONS},
    "csv": CsvFormat(),
    "tsv": CsvFormat(),
    "xlsx": XlsxFormat(),
    "docx": DocxFormat(),
    "pdf": PdfFormat(),
}


def format_for(ext: str) -> Format:
    """The handler for a file extension. A type we have no handler for is treated as text only if its bytes are text."""
    return _REGISTRY.get((ext or "").lower().lstrip("."), _GENERIC)


def check_creatable(ext: str) -> None:
    ext = (ext or "").lower()
    if ext in BLOCKED_EXTENSIONS:
        raise TableError(f"'.{ext}' files are programs or scripts, so they are not created or stored as documents.")
    if ext in UNSUPPORTED_CREATE:
        raise TableError(UNSUPPORTED_CREATE[ext])


def supported_types() -> list[str]:
    return sorted(_REGISTRY)
