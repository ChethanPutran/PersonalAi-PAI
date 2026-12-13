"""Create and extend ``.xlsx`` files the user keeps in PAI (a spending log, a list ...). Pure functions: bytes in, bytes out.

Safety rules:
  * A text cell is ALWAYS stored as text. A value like ``=HYPERLINK(...)`` or ``+cmd|...`` is never a formula, so opening
    the file in Excel cannot run anything (spreadsheet formula injection).
  * Only plain values are accepted: text, numbers, true/false and ISO dates (``2026-12-09`` becomes a real date cell).
  * Editing refuses a workbook that has charts, images or macros (saving through this code would silently drop them),
    and one that is too large to rewrite in memory.
  * Limits: columns, rows per call and total rows are capped; a request over a cap is refused, never cut.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Sequence
from datetime import date
from typing import Any

from pai.documents.tables import MAX_CELL_CHARS, MAX_COLS, MAX_ROWS, MAX_UNCOMPRESSED_BYTES, TableError

MAX_ROWS_PER_CALL = 200
MAX_EDIT_BYTES = 10 * 1024 * 1024
_NUMBER = re.compile(r"-?\d+(\.\d+)?")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LOSSY_PARTS = ("xl/charts/", "xl/drawings/", "xl/media/", "xl/vbaProject.bin", "xl/pivotTables/", "xl/embeddings/")


def _openpyxl() -> Any:
    try:
        import openpyxl

        return openpyxl
    except ImportError:
        raise TableError("Excel files need the 'openpyxl' package on the server (uv add openpyxl)") from None


def clean_value(v: Any) -> Any:
    """A cell value the file may hold. Numbers stay numbers, '2026-12-09' becomes a date, plain numeric text becomes a number."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip()
        if _ISO_DATE.fullmatch(s):
            try:
                return date.fromisoformat(s)
            except ValueError:
                pass
        if _NUMBER.fullmatch(s):
            return float(s) if "." in s else int(s)
        return v[:MAX_CELL_CHARS]
    raise TableError("A cell can hold text, a number, true/false or a date (YYYY-MM-DD).")


def _put(ws: Any, row: int, col: int, v: Any) -> None:
    value = clean_value(v)
    cell = ws.cell(row=row, column=col)
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"  # text, whatever it starts with: never a formula
    elif isinstance(value, date):
        cell.number_format = "yyyy-mm-dd"


def _header(columns: Sequence[Any]) -> list[str]:
    cols = [re.sub(r"\s+", " ", str(c).strip())[:80] for c in columns or []]
    if not cols or any(not c for c in cols):
        raise TableError('Give the column names, for example ["Date", "Category", "Description", "Amount"].')
    if len(cols) > MAX_COLS:
        raise TableError(f"At most {MAX_COLS} columns.")
    if len({c.lower() for c in cols}) != len(cols):
        raise TableError("Column names must be different from each other.")
    return cols


def _row_values(row: Any, header: list[str]) -> list[Any]:
    """A row as a list in column order. A row is a list (by position) or an object keyed by column name."""
    if isinstance(row, dict):
        lookup = {h.lower(): i for i, h in enumerate(header)}
        out: list[Any] = [None] * len(header)
        for k, v in row.items():
            i = lookup.get(str(k).strip().lower())
            if i is None:
                raise TableError(f"There is no column called '{k}'. Columns: {', '.join(header)}")
            out[i] = v
        return out
    if isinstance(row, (list, tuple)):
        if len(row) > len(header):
            raise TableError(
                f"A row has {len(row)} values but the sheet has {len(header)} columns: {', '.join(header)}"
            )
        return list(row) + [None] * (len(header) - len(row))
    raise TableError("A row is a list of values or an object of {column: value}.")


def new_workbook(columns: Sequence[Any], rows: Sequence[Any] = (), sheet: str = "Sheet1") -> tuple[bytes, int]:
    """(file bytes, rows added) of a new workbook: bold header row, frozen, then the given rows."""
    openpyxl = _openpyxl()
    header = _header(columns)
    if len(rows) > MAX_ROWS_PER_CALL:
        raise TableError(f"At most {MAX_ROWS_PER_CALL} rows at a time.")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\\/*?:\[\]]", " ", sheet or "Sheet1").strip()[:31] or "Sheet1"
    from openpyxl.styles import Font

    for c, name in enumerate(header, 1):
        _put(ws, 1, c, name)
        ws.cell(row=1, column=c).font = Font(bold=True)
        ws.column_dimensions[ws.cell(row=1, column=c).column_letter].width = max(14, min(len(name) + 4, 40))
    ws.freeze_panes = "A2"
    for r, row in enumerate(rows, 2):
        for c, v in enumerate(_row_values(row, header), 1):
            _put(ws, r, c, v)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue(), len(rows)


def _check_editable(path: Any) -> None:
    import os

    if os.path.getsize(path) > MAX_EDIT_BYTES:
        raise TableError("This workbook is too large to edit here.")
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if sum(i.file_size for i in z.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise TableError("this workbook is too large to open safely")
    except zipfile.BadZipFile:
        raise TableError("this is not a valid .xlsx file") from None
    lossy = [n for n in names if n.startswith(_LOSSY_PARTS) or n in _LOSSY_PARTS]
    if lossy:
        raise TableError(
            "This workbook has charts, images, pivot tables or macros that editing it here would lose, so it was not changed."
        )


def append_rows(path: Any, rows: Sequence[Any], sheet: str | None = None) -> tuple[bytes, int, int, str]:
    """(new file bytes, rows added, total data rows, sheet name). Rows go after the last row that holds anything."""
    openpyxl = _openpyxl()
    if not rows:
        raise TableError("There are no rows to add.")
    if len(rows) > MAX_ROWS_PER_CALL:
        raise TableError(f"At most {MAX_ROWS_PER_CALL} rows at a time.")
    _check_editable(path)
    with open(path, "rb") as fh:
        try:
            wb = openpyxl.load_workbook(fh, data_only=False)  # keep existing formulas: only the new rows are written
        except Exception as exc:  # noqa: BLE001 - third-party parser, reported as TableError
            raise TableError(f"could not open this workbook ({type(exc).__name__})") from None
    try:
        if sheet:
            names = {n.lower(): n for n in wb.sheetnames}
            if str(sheet).lower() not in names:
                raise TableError(f"There is no sheet called '{sheet}'. Sheets: {', '.join(wb.sheetnames)}")
            ws = wb[names[str(sheet).lower()]]
        else:
            ws = wb.worksheets[0]
        header = [
            str(c.value).strip() if c.value not in (None, "") else ""
            for c in next(ws.iter_rows(min_row=1, max_row=1), [])
        ]
        header = [h for h in header]
        while header and not header[-1]:
            header.pop()
        if not header:
            raise TableError("The sheet has no header row to match the new rows to.")
        last = 1
        for r in range(ws.max_row, 0, -1):
            if any(c.value not in (None, "") for c in ws[r]):
                last = r
                break
        if last - 1 + len(rows) > MAX_ROWS:
            raise TableError(f"The sheet would pass {MAX_ROWS} rows.")
        for i, row in enumerate(rows, 1):
            for c, v in enumerate(_row_values(row, header), 1):
                _put(ws, last + i, c, v)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue(), len(rows), last - 1 + len(rows), ws.title
    finally:
        wb.close()
