"""Excel/CSV tools of the documents plugin: reading, exact arithmetic, "this month", and the capabilities end to end."""

import asyncio
import io
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

openpyxl = pytest.importorskip("openpyxl")

from pai.documents import tables as T
from pai.documents.handlers import build_document_capabilities
from pai.documents.uploads import DocumentUploads, UploadError, extract_pages

TODAY = date(2026, 12, 9)


def make_xlsx(path: Path, rows, sheet="Spending", extra_sheet=False):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    for r in rows:
        ws.append(r)
    if extra_sheet:
        wb.create_sheet("Notes").append(["a"])
    wb.properties.creator = "Asha"
    wb.save(path)
    return path


SPENDING = [
    ["Date", "Category", "Description", "Amount"],
    [datetime(2026, 12, 1), "Food", "lunch", 0.1],
    [datetime(2026, 12, 2), "Food", "dinner", 0.2],
    ["03/12/2026", "Travel", "cab", "₹1,200.50"],  # day-first text date, currency text
    [datetime(2026, 12, 4), "Travel", "bus", "(45.00)"],  # accounting negative = refund
    [datetime(2026, 11, 20), "Food", "last month", 999],
    [datetime(2026, 12, 5), "Misc", "unknown price", "n/a"],  # not a number: must be reported, not summed
    [None, None, None, None],  # blank row
    ["not a date", "Food", "bad date", 5],
]


@pytest.fixture
def xlsx(tmp_path):
    return make_xlsx(tmp_path / "spending.xlsx", SPENDING, extra_sheet=True)


def test_reads_sheets_header_and_normalises_dates(xlsx):
    sheets, meta = T.read_workbook(xlsx, "xlsx")
    assert [s.name for s in sheets] == ["Spending", "Notes"] and meta["author"] == "Asha"
    s = sheets[0]
    assert s.header == ["Date", "Category", "Description", "Amount"] and len(s.rows) == 7  # blank row dropped
    assert s.rows[0][0] == "2026-12-01"


def test_month_total_is_exact_and_unreadable_cells_are_reported(xlsx):
    s = T.pick_sheet(T.read_workbook(xlsx, "xlsx")[0], None)
    out = T.query(
        s,
        filters=[{"column": "Date", "op": "month", "value": "this_month"}],
        group_by=["Category"],
        aggregate=[{"column": "Amount", "fn": "sum"}],
        sort="-sum(Amount)",
        today=TODAY,
    )
    by = {g["Category"]: g for g in out["groups"]}
    assert by["Food"]["sum(Amount)"] == 0.3  # 0.1 + 0.2, not 0.30000000000000004
    assert by["Travel"]["sum(Amount)"] == 1155.5  # 1200.50 - 45.00
    assert by["Misc"]["sum(Amount)"] is None
    assert out["matched_rows"] == 5  # November row and the bad-date row are out
    assert out["skipped"] == {"unreadable_dates": 1, "non_numeric_Amount": 1}
    assert out["groups"][0]["Category"] == "Travel"  # sorted by total, descending


def test_grand_total_without_grouping_and_last_month(xlsx):
    s = T.read_workbook(xlsx, "xlsx")[0][0]
    tot = T.query(
        s,
        filters=[{"column": "Date", "op": "month", "value": "2026-11"}],
        aggregate=[{"column": "Amount", "fn": "sum"}],
        today=TODAY,
    )
    assert tot["groups"][0]["sum(Amount)"] == 999
    jan = T.query(
        s,
        filters=[{"column": "Date", "op": "month", "value": "last_month"}],
        aggregate=[{"column": "Amount", "fn": "sum"}],
        today=date(2026, 1, 10),
    )
    assert jan["matched_rows"] == 0  # last month of January is December 2025: nothing


def test_filters_and_errors_are_plain(xlsx):
    s = T.read_workbook(xlsx, "xlsx")[0][0]
    big = T.query(s, filters=[{"column": "Amount", "op": "gt", "value": 100}], today=TODAY)
    assert {r[2] for r in big["rows"]} == {"cab", "last month"}
    with pytest.raises(T.TableError, match=r"no column called 'Price'.*Date, Category"):
        T.query(s, aggregate=[{"column": "Price", "fn": "sum"}])
    with pytest.raises(T.TableError, match="op"):
        T.query(s, filters=[{"column": "Amount", "op": "drop table", "value": 1}])
    with pytest.raises(T.TableError, match="fn must be"):
        T.query(s, aggregate=[{"column": "Amount", "fn": "median"}])
    with pytest.raises(T.TableError, match="month is"):
        T.query(s, filters=[{"column": "Date", "op": "month", "value": "soon"}])


@pytest.mark.parametrize(
    "raw,want",
    [
        (5, "5"),
        (1.5, "1.5"),
        ("1,234.50", "1234.50"),
        ("₹1,200", "1200"),
        ("$12", "12"),
        ("(45.00)", "-45.00"),
        ("-3", "-3"),
        ("abc", None),
        ("", None),
        (None, None),
        (True, None),
        ("1,5", None),
        ("INV-1001", None),
        ("12abc34", None),
        ("1e400", None),
        ("1,234,567", "1234567"),
        ("USD 12.50", "12.50"),
    ],
)
def test_to_number(raw, want):
    got = T.to_number(raw)
    assert (got is None) if want is None else got == Decimal(want)


def test_profile_is_computed_in_code(xlsx):
    prof = T.profile(T.read_workbook(xlsx, "xlsx")[0][0])
    cols = {c["column"]: c for c in prof["columns"]}
    assert cols["Category"]["type"] == "text" and cols["Category"]["top"][0] == {"value": "Food", "count": 4}
    assert cols["Amount"]["type"] == "number"


def test_csv_with_semicolons_and_bom(tmp_path):
    p = tmp_path / "x.csv"
    p.write_bytes("﻿Date;Amount\n2026-12-01;10\n2026-12-02;5\n".encode())
    s = T.read_workbook(p, "csv")[0][0]
    assert s.header == ["Date", "Amount"]
    assert T.query(s, aggregate=[{"column": "Amount", "fn": "sum"}])["groups"][0]["sum(Amount)"] == 15


def test_bad_and_oversized_workbooks_are_refused(tmp_path, monkeypatch):
    fake = tmp_path / "fake.xlsx"
    fake.write_bytes(b"PK this is not a zip")
    with pytest.raises(T.TableError, match="not a valid"):
        T.read_workbook(fake, "xlsx")
    ok = make_xlsx(tmp_path / "ok.xlsx", [["a"], [1]])
    monkeypatch.setattr(T, "MAX_UNCOMPRESSED_BYTES", 10)  # a zip bomb declares a huge size: refused before opening
    with pytest.raises(T.TableError, match="too large"):
        T.read_workbook(ok, "xlsx")


def test_row_cap_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "MAX_ROWS", 3)
    p = make_xlsx(tmp_path / "big.xlsx", [["a"]] + [[i] for i in range(10)])
    s = T.read_workbook(p, "xlsx")[0][0]
    assert s.truncated and len(s.rows) == 3 and s.total_rows == 10
    assert "partial" in T.query(s, aggregate=[{"column": "a", "fn": "sum"}])["warning"]


def test_formulas_are_not_evaluated(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["a"])
    ws.append(["=1+1"])
    ws.append(['=HYPERLINK("http://evil","x")'])
    wb.save(tmp_path / "f.xlsx")
    s = T.read_workbook(tmp_path / "f.xlsx", "xlsx")[0][0]
    assert all(r[0] in (None, "") for r in s.rows)  # never computed: only cached values are read (none saved here)


# ---- the capabilities, end to end through real uploads -------------------------------------------------------------


class FakeLLM:
    def __init__(self):
        self.seen = []

    async def generate_request(self, request, route=None):
        self.seen.append(request.messages[-1].content)
        return SimpleNamespace(content="Summary: spending is mostly travel.")


@pytest.fixture
def world(tmp_path, xlsx):
    uploads = DocumentUploads(tmp_path / "up", index=None)
    llm = FakeLLM()
    caps = {
        c.id: c.handler for c in build_document_capabilities(SimpleNamespace(uploads=uploads), llm=llm, timezone="UTC")
    }
    # the month filter uses "today"; pin it through the upload's own clock-free path by passing explicit months in tests
    return uploads, caps, llm, xlsx


@pytest.mark.asyncio
async def test_upload_list_parse_query_summarize(world):
    uploads, caps, llm, xlsx = world
    up = await uploads.upload("u1", "My Spending.xlsx", xlsx.read_bytes())
    listed = await caps["document.list"]({}, user_id="u1")
    assert listed["documents"][0]["name"] == "My Spending.xlsx"
    parsed = await caps["document.parse"]({"name": "my spending.XLSX"}, user_id="u1")  # by name, case-insensitive
    assert (
        parsed["type"] == "xlsx"
        and parsed["kind"] == "table"
        and parsed["sheets"][0]["columns"][0] == "Date"
        and parsed["metadata"]["author"] == "Asha"
    )
    q = await caps["document.query_table"](
        {
            "doc_id": up["id"],
            "filters": [{"column": "Date", "op": "month", "value": "2026-12"}],
            "group_by": ["Category"],
            "aggregate": [{"column": "Amount", "fn": "sum"}],
        },
        user_id="u1",
    )
    assert {g["Category"]: g["sum(Amount)"] for g in q["groups"]}["Travel"] == 1155.5 and q[
        "file"
    ] == "My Spending.xlsx"
    s = await caps["document.summarize"]({"doc_id": up["id"]}, user_id="u1")
    assert s["text"].startswith("Summary")
    assert (
        '"column": "Amount"' in llm.seen[0] and "<<<BEGIN_TEXT>>>" in llm.seen[0]
    )  # figures computed first, then described
    tables = await caps["document.extract_tables"](
        {"doc_id": up["id"], "sheet": "Spending", "max_rows": 2}, user_id="u1"
    )
    assert (
        tables["tables"][0]["row_count"] == 7
        and len(tables["tables"][0]["rows"]) == 2
        and tables["tables"][0]["truncated"]
    )


@pytest.mark.asyncio
async def test_other_users_file_is_not_found_and_names_must_be_unambiguous(world):
    uploads, caps, _llm, xlsx = world
    a = await uploads.upload("u1", "a.xlsx", xlsx.read_bytes())
    with pytest.raises(ValueError, match="not found"):
        await caps["document.query_table"]({"doc_id": a["id"]}, user_id="u2")
    with pytest.raises(ValueError, match="no uploaded file called"):
        await caps["document.parse"]({"name": "a.xlsx"}, user_id="u2")
    await uploads.upload("u1", "a.xlsx", xlsx.read_bytes())
    with pytest.raises(ValueError, match="Several"):
        await caps["document.parse"]({"name": "a.xlsx"}, user_id="u1")
    with pytest.raises(ValueError, match="Say which file"):
        await caps["document.parse"]({}, user_id="u1")


@pytest.mark.asyncio
async def test_unsupported_inputs_are_plain_errors(world, tmp_path):
    uploads, caps, _llm, xlsx = world
    t = await uploads.upload("u1", "n.txt", b"hello world")
    with pytest.raises(ValueError, match="not a spreadsheet"):
        await caps["document.query_table"]({"doc_id": t["id"]}, user_id="u1")
    with pytest.raises(ValueError, match="Excel, CSV and Word"):
        await caps["document.extract_tables"]({"doc_id": t["id"]}, user_id="u1")
    assert (await caps["document.parse"]({"doc_id": t["id"]}, user_id="u1"))["text"] == "hello world"
    with pytest.raises(UploadError):  # a renamed non-Excel file is refused at upload
        await uploads.upload("u1", "evil.xlsx", b"MZ not a zip")
    with pytest.raises(UploadError):  # macro workbooks are not accepted
        await uploads.upload("u1", "m.xlsm", xlsx.read_bytes())
    bad = await uploads.upload("u1", "broken.xlsx", b"PK not really a zip")
    with pytest.raises(ValueError, match="not a valid"):
        await caps["document.parse"]({"doc_id": bad["id"]}, user_id="u1")


def test_xlsx_is_searchable_and_attachable_as_text(xlsx):
    text = extract_pages(xlsx, "xlsx")[0][1]
    assert "Category: Travel" in text and "Amount: 0.1" in text


def test_summarize_is_offered_only_with_a_model():
    ids = {c.id for c in build_document_capabilities(SimpleNamespace(uploads=None))}
    assert "document.summarize" not in ids and "document.query_table" in ids


@pytest.mark.asyncio
async def test_document_list_returns_every_upload_newest_first_and_only_the_users_own(world):
    uploads, caps, _llm, xlsx = world
    for name, data in (("a.txt", b"hi"), ("b.xlsx", xlsx.read_bytes()), ("c.csv", b"x\n1\n")):
        await uploads.upload("u1", name, data)
    await uploads.upload("u2", "secret.txt", b"nope")
    got = await caps["document.list"]({}, user_id="u1")
    assert got["total"] == 3 and not got["truncated"]
    assert [d["name"] for d in got["documents"]] == ["c.csv", "b.xlsx", "a.txt"]
    assert [d["type"] for d in got["documents"]] == ["csv", "xlsx", "txt"]
    assert all(
        d["indexed"] is False and d["status"] == "uploaded" and d["id"].startswith("doc_") for d in got["documents"]
    )
    assert "secret.txt" not in str(got)
    assert (await caps["document.list"]({"limit": 1}, user_id="u1"))["truncated"] is True
    assert (await caps["document.list"]({}, user_id="nobody"))["documents"] == []


# ---- creating and extending a spending log -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_log_then_add_then_summarize_a_month_later(world):
    """The whole story: 'start tracking my spending', then later 'add this' and 'what did I spend this month'."""
    _uploads, caps, _llm, _x = world
    made = await caps["document.create"](
        {
            "name": "spending",
            "columns": ["Date", "Category", "Description", "Amount"],
            "rows": [{"Date": "2026-12-09", "Category": "Food", "Description": "lunch", "Amount": 250}],
        },
        user_id="u1",
    )
    assert made["name"] == "spending.xlsx" and made["kind"] == "table"
    # later, by name only (no id remembered)
    add = await caps["document.write"](
        {
            "name": "spending.xlsx",
            "rows": [["2026-12-10", "Travel", "cab", 120.5], {"Date": "2026-12-11", "Amount": 80, "Category": "Food"}],
        },
        user_id="u1",
    )
    assert add["added"] == 2 and add["total_rows"] == 3
    q = await caps["document.query_table"](
        {
            "name": "spending.xlsx",
            "filters": [{"column": "Date", "op": "month", "value": "2026-12"}],
            "group_by": ["Category"],
            "aggregate": [{"column": "Amount", "fn": "sum"}],
        },
        user_id="u1",
    )
    assert {g["Category"]: g["sum(Amount)"] for g in q["groups"]} == {"Food": 330.0, "Travel": 120.5}
    parsed = await caps["document.parse"]({"name": "spending.xlsx"}, user_id="u1")
    assert parsed["sheets"][0]["rows"][0][0] == "2026-12-09"  # a real date cell, shown as ISO
    listed = await caps["document.list"]({}, user_id="u1")
    assert [d["name"] for d in listed["documents"]] == ["spending.xlsx"]  # still ONE file, grown in place


@pytest.mark.asyncio
async def test_create_refuses_a_name_that_exists_and_bad_input(world):
    _uploads, caps, _llm, _x = world
    await caps["document.create"]({"name": "log.xlsx", "columns": ["A", "B"]}, user_id="u1")
    with pytest.raises(ValueError, match=r"already have a file called 'LOG.xlsx'"):
        await caps["document.create"]({"name": "LOG.xlsx", "columns": ["A"]}, user_id="u1")
    await caps["document.create"]({"name": "log.xlsx", "columns": ["A"]}, user_id="u2")  # another user: fine
    for bad, msg in (
        ({"name": "x.exe", "columns": ["A"]}, "programs or scripts"),
        ({"name": "y.xlsx", "columns": []}, "columns"),
        ({"name": "y.xlsx", "columns": ["A", "a"]}, "different"),
        ({"name": "y.xlsx", "columns": ["A"], "rows": [[1, 2]]}, "1 columns"),
        ({"name": "y.xlsx", "columns": ["A"], "rows": [{"Z": 1}]}, "no column called 'Z'"),
        ({"name": "y.xlsx", "columns": ["A"], "rows": [[{"x": 1}]]}, "A cell can hold"),
    ):
        with pytest.raises(ValueError, match=msg):
            await caps["document.create"](bad, user_id="u1")


@pytest.mark.asyncio
async def test_text_is_never_stored_as_a_formula(world, tmp_path):
    import zipfile

    uploads, caps, _llm, _x = world
    made = await caps["document.create"](
        {
            "name": "inj.xlsx",
            "columns": ["Note"],
            "rows": [['=HYPERLINK("http://evil","x")'], ["+1+1"], ["@SUM(A1)"], ["-2+3"]],
        },
        user_id="u1",
    )
    _rec, path = uploads.locate("u1", made["id"])
    with zipfile.ZipFile(path) as z:
        sheet = z.read("xl/worksheets/sheet1.xml").decode()
    assert "<f>" not in sheet and "<f " not in sheet  # no formula element anywhere
    parsed = await caps["document.parse"]({"doc_id": made["id"]}, user_id="u1")
    assert parsed["sheets"][0]["rows"][0] == ['=HYPERLINK("http://evil","x")']  # the text is kept as text


@pytest.mark.asyncio
async def test_add_rows_keeps_old_rows_formulas_and_a_backup(world, tmp_path):
    uploads, caps, _llm, _x = world
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Item", "Qty", "Double"])
    ws.append(["a", 2, "=B2*2"])
    p = tmp_path / "f.xlsx"
    wb.save(p)
    up = await uploads.upload("u1", "f.xlsx", p.read_bytes())
    await caps["document.write"]({"doc_id": up["id"], "rows": [["b", 5]]}, user_id="u1")
    _rec, path = uploads.locate("u1", up["id"])
    wb2 = openpyxl.load_workbook(io.BytesIO(path.read_bytes()))
    assert (
        wb2.active["C2"].value == "=B2*2" and wb2.active["A3"].value == "b" and wb2.active["B3"].value == 5
    )  # formula kept
    assert path.with_suffix(".prev").exists()  # one step back
    assert openpyxl.load_workbook(io.BytesIO(path.with_suffix(".prev").read_bytes())).active.max_row == 2


@pytest.mark.asyncio
async def test_add_rows_to_a_file_with_charts_is_refused_and_unchanged(world, tmp_path):
    import zipfile

    uploads, caps, _llm, xlsx = world
    p = tmp_path / "chart.xlsx"
    with zipfile.ZipFile(xlsx) as src, zipfile.ZipFile(p, "w") as dst:
        for n in src.namelist():
            dst.writestr(n, src.read(n))
        dst.writestr("xl/charts/chart1.xml", "<c/>")
    up = await uploads.upload("u1", "chart.xlsx", p.read_bytes())
    before = uploads.locate("u1", up["id"])[1].read_bytes()
    with pytest.raises(ValueError, match="charts, images"):
        await caps["document.write"]({"doc_id": up["id"], "rows": [["x"]]}, user_id="u1")
    assert uploads.locate("u1", up["id"])[1].read_bytes() == before


@pytest.mark.asyncio
async def test_concurrent_adds_lose_nothing(world):
    _uploads, caps, _llm, _x = world
    await caps["document.create"]({"name": "c.xlsx", "columns": ["N"]}, user_id="u1")
    await asyncio.gather(*[caps["document.write"]({"name": "c.xlsx", "rows": [[i]]}, user_id="u1") for i in range(15)])
    got = await caps["document.query_table"](
        {"name": "c.xlsx", "aggregate": [{"column": "N", "fn": "count"}]}, user_id="u1"
    )
    assert got["matched_rows"] == 15 and got["groups"][0]["rows"] == 15


@pytest.mark.asyncio
async def test_other_users_cannot_add_and_row_limits(world):
    uploads, caps, _llm, _x = world
    made = await caps["document.create"]({"name": "p.xlsx", "columns": ["N"]}, user_id="u1")
    with pytest.raises(ValueError, match="not found"):
        await caps["document.write"]({"doc_id": made["id"], "rows": [[1]]}, user_id="u2")
    with pytest.raises(ValueError, match="At most 200"):
        await caps["document.write"]({"doc_id": made["id"], "rows": [[i] for i in range(201)]}, user_id="u1")
    with pytest.raises(ValueError, match="no rows"):
        await caps["document.write"]({"doc_id": made["id"], "rows": []}, user_id="u1")
    t = await uploads.upload("u1", "t.txt", b"x")
    got = await caps["document.write"](
        {"doc_id": t["id"], "content": "more"}, user_id="u1"
    )  # a text file takes text, not rows
    assert got["mode"] == "append" and got["added_chars"] == 4


@pytest.mark.asyncio
async def test_editing_an_indexed_file_drops_its_stale_index(tmp_path, xlsx):
    removed = []

    class Idx:
        async def remove(self, user_id, device, paths=(), **kw):
            removed.extend(paths)

    uploads = DocumentUploads(tmp_path / "u", index=Idx())
    caps = {c.id: c.handler for c in build_document_capabilities(SimpleNamespace(uploads=uploads))}
    up = await uploads.upload("u1", "s.xlsx", xlsx.read_bytes())
    rec = uploads._own("u1", up["id"])
    rec["status"] = "indexed"
    await caps["document.write"]({"doc_id": up["id"], "rows": [["2026-12-20", "Food", "x", 1]]}, user_id="u1")
    assert removed and uploads.get("u1", up["id"])["status"] == "uploaded"
