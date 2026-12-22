"""Read spreadsheets (``.xlsx``, ``.csv``) into plain tables and answer filter / group / sum questions IN CODE.

Why code and not the model: totals of money must be exact. The model only ever sees the finished numbers.

Safety (the file is data someone may have crafted, e.g. downloaded):
  * ``.xlsx`` is a zip: the declared uncompressed size is checked BEFORE it is opened (zip-bomb guard); it is opened
    read-only with ``data_only=True`` so formulas are never evaluated (only the values Excel saved are read) and macros
    do not exist in ``.xlsx``;
  * hard caps on sheets, rows and columns; a sheet that was cut says so (``truncated``);
  * cell text is untrusted DATA and stays inside tool results (never an instruction).
Sums use ``Decimal`` so 0.1 + 0.2 is 0.3. Cells that cannot be read as a number or a date are COUNTED and reported
(``skipped``), never silently dropped or guessed.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

MONTHS_PER_YEAR = 12
BETWEEN_BOUNDS = 2  # a `between` filter value is [from, to]
MAX_SHEETS = 20
MAX_ROWS = 50_000
MAX_COLS = 100
MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
MAX_CELL_CHARS = 500
OPS = {"eq", "ne", "gt", "gte", "lt", "lte", "contains", "in", "between", "month"}
FUNCS = {"sum", "avg", "min", "max", "count"}


class TableError(ValueError):
    """A request or file the table tools refuse. The message is plain and safe to show."""


@dataclass
class Sheet:
    name: str
    header: list[str]
    rows: list[list[Any]]
    truncated: bool = False
    total_rows: int = 0
    notes: list[str] = field(default_factory=list)


# ------------------------------------------------------------------------------------------------ reading


def _clean_header(raw: Sequence[Any]) -> list[str]:
    names: list[str] = []
    for i, h in enumerate(raw):
        n = re.sub(r"\s+", " ", str(h).strip()) if h not in (None, "") else f"Column {i + 1}"
        base, k = n[:80], 2
        while n[:80] in names:
            n = f"{base} ({k})"
            k += 1
        names.append(n[:80])
    return names


def _cell(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat(timespec="minutes")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, str):
        return v.strip()[:MAX_CELL_CHARS]
    if isinstance(v, timedelta):
        return str(v)
    return v


def _build(name: str, grid: list[list[Any]], total: int, truncated: bool) -> Sheet:
    grid = [r for r in grid if any(c not in (None, "") for c in r)]  # blank rows carry nothing
    if not grid:
        return Sheet(name, [], [], truncated, total)
    width = min(max(len(r) for r in grid), MAX_COLS)
    notes = [f"only the first {MAX_COLS} columns were read"] if max(len(r) for r in grid) > MAX_COLS else []
    header = _clean_header((grid[0] + [None] * width)[:width])
    rows = [(r + [None] * width)[:width] for r in grid[1:]]
    return Sheet(name, header, rows, truncated, total, notes)


def _read_xlsx(path: Path) -> tuple[list[Sheet], dict[str, Any]]:
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNCOMPRESSED_BYTES:
                raise TableError("this workbook is too large to open safely")
    except zipfile.BadZipFile:
        raise TableError("this is not a valid .xlsx file") from None
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise TableError("Excel files need the 'openpyxl' package on the server (uv add openpyxl)") from None
    fh = open(path, "rb")  # a file OBJECT: openpyxl refuses a path whose extension is not .xlsx (uploads are .bin)
    try:
        wb = load_workbook(fh, read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - third-party parser, reported as TableError
        fh.close()
        raise TableError(f"could not open this workbook ({type(exc).__name__})") from None
    try:
        p = wb.properties
        meta = {
            k: (v.isoformat() if isinstance(v, datetime) else v)
            for k, v in {"title": p.title, "author": p.creator, "created": p.created, "modified": p.modified}.items()
            if v
        }
        sheets: list[Sheet] = []
        for ws in wb.worksheets[:MAX_SHEETS]:
            grid, total = [], 0
            for row in ws.iter_rows(values_only=True):
                total += 1
                if total > MAX_ROWS + 1:
                    continue  # keep counting, stop storing
                grid.append([_cell(c) for c in row[: MAX_COLS + 1]])
            sheets.append(_build(ws.title, grid, max(total - 1, 0), total > MAX_ROWS + 1))
        if len(wb.worksheets) > MAX_SHEETS:
            meta["note"] = f"only the first {MAX_SHEETS} sheets were read"
        return sheets, meta
    finally:
        wb.close()
        fh.close()


def _read_csv(path: Path) -> tuple[list[Sheet], dict[str, Any]]:
    raw = path.read_bytes()[: 16 * 1024 * 1024].decode("utf-8-sig", "replace")
    try:
        dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    grid, total = [], 0
    for row in csv.reader(io.StringIO(raw), dialect):
        total += 1
        if total <= MAX_ROWS + 1:
            grid.append([_cell(c) for c in row[: MAX_COLS + 1]])
    return [_build("Sheet1", grid, max(total - 1, 0), total > MAX_ROWS + 1)], {}


def read_workbook(path: Path, ext: str) -> tuple[list[Sheet], dict[str, Any]]:
    """(sheets, metadata) of an ``xlsx`` or ``csv`` file. Raises TableError."""
    if ext == "xlsx":
        return _read_xlsx(path)
    if ext == "csv":
        return _read_csv(path)
    raise TableError(f"'.{ext}' files have no tables to read here (supported: xlsx, csv)")


def pick_sheet(sheets: list[Sheet], name: str | None) -> Sheet:
    if not sheets:
        raise TableError("this file has no sheets")
    if not name:
        return sheets[0]
    for s in sheets:
        if s.name.lower() == str(name).strip().lower():
            return s
    raise TableError(f"There is no sheet called '{name}'. Sheets: {', '.join(s.name for s in sheets)}")


# ------------------------------------------------------------------------------------------------ values

# Only these are stripped as currency: a symbol or a 3-letter code next to the number. Any other letter makes the cell
# text (``INV-1001``, ``12abc34`` are identifiers, not numbers).
_CURRENCY = re.compile(r"[$€£¥₹₽₩₺฿\s]|(?<![A-Za-z])(?:USD|EUR|GBP|INR|JPY|CNY|RUB|Rs\.?)(?![A-Za-z])")
# Plain digits or thousands groups of exactly three ("1,5" is ambiguous and is NOT read as 15), optional decimals,
# optional small exponent (1e400 would make later arithmetic raise).
_NUMBER = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?(?:[eE][+-]?\d{1,2})?")
_MAX_NUMBER_CHARS = 64
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
)


def to_number(v: Any) -> Decimal | None:
    """A cell as an exact number: 1200, '1,200.50', '₹1,200', '$12', '(45.00)' (= -45). None when it is not a number."""
    if isinstance(v, bool) or v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    s = str(v).strip()
    neg = s.startswith("(") and s.endswith(")")
    s = _CURRENCY.sub("", s).strip("()")
    if not s or len(s) > _MAX_NUMBER_CHARS or not re.search(r"\d", s) or not _NUMBER.fullmatch(s):
        return None
    try:
        d = Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None
    return -d if neg else d


def to_date(v: Any) -> date | None:
    """A cell as a date. ISO first, then day-first formats (d/m/Y). Day-first is an assumption and is reported."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip()
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    return None


def resolve_month(value: Any, today: date) -> tuple[date, date]:
    """'this_month' | 'last_month' | 'YYYY-MM' -> (first day, last day)."""
    v = str(value).strip().lower()
    if v == "this_month":
        y, m = today.year, today.month
    elif v == "last_month":
        y, m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    else:
        mm = re.fullmatch(r"(\d{4})-(\d{2})", v)
        if not mm or not 1 <= int(mm.group(2)) <= MONTHS_PER_YEAR:
            raise TableError("a month is 'this_month', 'last_month' or 'YYYY-MM'")
        y, m = int(mm.group(1)), int(mm.group(2))
    first = date(y, m, 1)
    last = (date(y + (m == MONTHS_PER_YEAR), m % MONTHS_PER_YEAR + 1, 1)) - timedelta(days=1)
    return first, last


def _col(sheet: Sheet, name: Any) -> int:
    want = str(name or "").strip().lower()
    for i, h in enumerate(sheet.header):
        if h.lower() == want:
            return i
    raise TableError(f"There is no column called '{name}'. Columns: {', '.join(sheet.header)}")


def _money(d: Decimal | float) -> float:
    return float(Decimal(str(d)).quantize(Decimal("0.01")))


# ------------------------------------------------------------------------------------------------ query


def _passes(cell: Any, f: dict[str, Any], today: date, skipped: dict[str, int]) -> bool:
    op = f["op"]
    val: Any = f.get("value")
    if op == "month" or (op == "between" and f.get("kind") == "date"):
        d = to_date(cell)
        if d is None:
            skipped["unreadable_dates"] = skipped.get("unreadable_dates", 0) + 1
            return False
        lo, hi = resolve_month(val, today) if op == "month" else (to_date(val[0]), to_date(val[1]))
        if lo is None or hi is None:
            raise TableError("a date range needs two dates, e.g. ['2026-12-01', '2026-12-31']")
        return lo <= d <= hi
    if op == "contains":
        return str(val).lower() in str(cell if cell is not None else "").lower()
    if op == "in":
        return str(cell).strip().lower() in {str(x).strip().lower() for x in (val if isinstance(val, list) else [val])}
    a, b = to_number(cell), to_number(val if op != "between" else val[0])
    if op in ("eq", "ne") and (a is None or b is None):  # text comparison
        same = str(cell if cell is not None else "").strip().lower() == str(val).strip().lower()
        return same if op == "eq" else not same
    if a is None:
        skipped["non_numeric_filter_cells"] = skipped.get("non_numeric_filter_cells", 0) + 1
        return False
    if b is None:
        raise TableError(f"'{val}' is not a number")
    if op == "between":
        c = to_number(val[1])
        if c is None:
            raise TableError("between needs two numbers")
        return b <= a <= c
    return {"eq": a == b, "ne": a != b, "gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]


def validate_filters(filters: Any) -> list[dict[str, Any]]:
    out = []
    for f in filters or []:
        if not isinstance(f, dict) or f.get("op") not in OPS or "column" not in f:
            raise TableError(f"a filter is {{column, op, value}} with op one of: {', '.join(sorted(OPS))}")
        if f["op"] == "between" and not (isinstance(f.get("value"), list) and len(f["value"]) == BETWEEN_BOUNDS):
            raise TableError("between needs value: [from, to]")
        out.append(f)
    return out[:10]


def query(
    sheet: Sheet,
    *,
    filters: Any = None,
    group_by: list[str] | None = None,
    aggregate: list[dict[str, str]] | None = None,
    sort: str | None = None,
    limit: int = 50,
    today: date | None = None,
) -> dict[str, Any]:
    """Filter rows, then (optionally) group and aggregate. ``aggregate`` items are {column, fn} with fn in sum/avg/min/max/count."""
    today = today or datetime.now(UTC).date()
    flt = validate_filters(filters)
    cols = [(_col(sheet, f["column"]), f) for f in flt]
    skipped: dict[str, int] = {}
    rows = [r for r in sheet.rows if all(_passes(r[i], f, today, skipped) for i, f in cols)]
    aggs: list[dict[str, Any]] = [
        {"column": a.get("column"), "fn": str(a.get("fn", "sum")).lower()} for a in (aggregate or [])
    ]
    for a in aggs:
        if a["fn"] not in FUNCS:
            raise TableError(f"fn must be one of: {', '.join(sorted(FUNCS))}")
        if a["fn"] != "count" or a["column"]:
            a["idx"] = _col(sheet, a["column"])
    gidx = [_col(sheet, g) for g in (group_by or [])]
    out: dict[str, Any] = {"sheet": sheet.name, "matched_rows": len(rows), "scanned_rows": len(sheet.rows)}
    if not aggs and not gidx:
        out["columns"] = sheet.header
        out["rows"] = rows[: max(1, min(limit, 200))]
        out["rows_shown"] = len(out["rows"])
    else:
        groups: dict[tuple[Any, ...], list[list[Any]]] = {}
        for r in rows:
            groups.setdefault(tuple(r[i] for i in gidx), []).append(r)
        result = []
        for key, members in groups.items():
            row: dict[str, Any] = {sheet.header[i]: k for i, k in zip(gidx, key, strict=False)}
            row["rows"] = len(members)
            for a in aggs:
                label = f"{a['fn']}({a['column']})" if a["column"] else "count"
                if a["fn"] == "count" and not a["column"]:
                    continue
                nums = [n for n in (to_number(m[a["idx"]]) for m in members) if n is not None]
                bad = len(members) - len(nums)
                if bad:
                    skipped[f"non_numeric_{a['column']}"] = skipped.get(f"non_numeric_{a['column']}", 0) + bad
                if a["fn"] == "count":
                    row[label] = len(nums)
                elif not nums:
                    row[label] = None
                else:
                    picked: dict[str, Decimal | float] = {
                        "sum": sum(nums),
                        "avg": sum(nums) / len(nums),
                        "min": min(nums),
                        "max": max(nums),
                    }
                    row[label] = _money(picked[a["fn"]])
            result.append(row)
        if sort:
            desc = sort.startswith("-")
            k = sort.lstrip("-")
            have = [r for r in result if r.get(k) is not None]
            none = [r for r in result if r.get(k) is None]  # groups with no value for it always go last
            have.sort(key=lambda r: r[k] if isinstance(r[k], (int, float)) else str(r[k]), reverse=desc)
            result = have + none
        out["groups"] = result[: max(1, min(limit, 200))]
        out["group_count"] = len(result)
    if skipped:
        out["skipped"] = skipped  # cells that could not be read as numbers/dates: they are NOT in the totals
    if sheet.truncated:
        out["warning"] = (
            f"the sheet has {sheet.total_rows} rows; only the first {MAX_ROWS} were read, so totals are partial"
        )
    return out


def profile(sheet: Sheet) -> dict[str, Any]:
    """Facts about every column, computed in code: numbers (count, sum, min, max), dates (range), text (top values)."""
    cols = []
    for i, name in enumerate(sheet.header):
        values = [r[i] for r in sheet.rows if r[i] not in (None, "")]
        nums = [n for n in (to_number(v) for v in values) if n is not None]
        dates = [d for d in (to_date(v) for v in values) if d is not None]
        info: dict[str, Any] = {"column": name, "filled": len(values), "empty": len(sheet.rows) - len(values)}
        if values and len(dates) >= 0.8 * len(values):
            info.update(type="date", from_=min(dates).isoformat(), to=max(dates).isoformat())
        elif values and len(nums) >= 0.8 * len(values):
            info.update(
                type="number",
                sum=_money(sum(nums)),
                min=_money(min(nums)),
                max=_money(max(nums)),
                average=_money(sum(nums) / len(nums)),
            )
        else:
            freq: dict[str, int] = {}
            for v in values:
                freq[str(v)] = freq.get(str(v), 0) + 1
            info.update(
                type="text",
                distinct=len(freq),
                top=[{"value": k, "count": c} for k, c in sorted(freq.items(), key=lambda x: (-x[1], x[0]))[:5]],
            )
        if "from_" in info:
            info["from"] = info.pop("from_")
        cols.append(info)
    return {
        "sheet": sheet.name,
        "rows": len(sheet.rows),
        "columns": cols,
        **({"warning": f"only the first {MAX_ROWS} of {sheet.total_rows} rows were read"} if sheet.truncated else {}),
    }


def sheet_as_text(sheets: list[Sheet], max_rows: int = 200) -> str:
    """A compact text form (for search indexing and chat attachments): one line per row, 'Column: value' pairs."""
    parts = []
    for s in sheets:
        parts.append(f"Sheet: {s.name}")
        for r in s.rows[:max_rows]:
            parts.append("; ".join(f"{h}: {v}" for h, v in zip(s.header, r, strict=False) if v not in (None, "")))
    return "\n".join(parts)
