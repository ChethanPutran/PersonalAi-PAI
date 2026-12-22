"""document.create / read / write / summarize work for ANY kind of file the registry knows (text of any extension, csv, xlsx,
docx, pdf), and say plainly what they cannot do."""

import io
from types import SimpleNamespace

import pytest

pytest.importorskip("openpyxl")
docx = pytest.importorskip("docx")

from pai.documents import formats as F
from pai.documents.handlers import build_document_capabilities
from pai.documents.uploads import DocumentUploads, UploadError


class FakeLLM:
    def __init__(self):
        self.seen = []

    async def generate_request(self, request, route=None):
        self.seen.append(request.messages[-1].content)
        return SimpleNamespace(content="A short summary.")


@pytest.fixture
def world(tmp_path):
    uploads = DocumentUploads(tmp_path / "up", index=None)
    llm = FakeLLM()
    caps = {
        c.id: c.handler for c in build_document_capabilities(SimpleNamespace(uploads=uploads), llm=llm, timezone="UTC")
    }
    return uploads, caps, llm


def u1(**k):
    return {"user_id": "u1", **k}


def _make_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 10 50 Td ({text}) Tj ET".encode()
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 100]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offs)
    return out + b"trailer<</Root 1 0 R/Size %d>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x)


MINI_PDF = _make_pdf("Hello PDF world")


# ---- the same four verbs, any type ---------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,content",
    [
        ("notes.md", "# Plan\n\nBuy milk."),
        ("todo.txt", "one\ntwo"),
        ("config.yaml", "a: 1\nb: [2, 3]"),
        ("data.json", '{"a": 1}'),
        ("page.html", "<p>hi</p>"),
        ("weird.customext", "plain text in an unknown type"),
    ],
)
async def test_text_of_any_extension_create_read_write_summarize(world, name, content):
    _uploads, caps, llm = world
    made = await caps["document.create"]({"name": name, "content": content}, user_id="u1")
    assert made["name"] == name and made["kind"] == "text"
    read = await caps["document.read"]({"name": name}, user_id="u1")
    assert read["kind"] == "text" and read["text"].strip() == content and not read["truncated"]
    if name != "data.json":
        w = await caps["document.write"]({"name": name, "content": "ADDED"}, user_id="u1")
        assert w["mode"] == "append"
        assert (await caps["document.read"]({"name": name}, user_id="u1"))["text"].rstrip().endswith("ADDED")
    s = await caps["document.summarize"]({"name": name}, user_id="u1")
    assert s["text"] == "A short summary." and "<<<BEGIN_TEXT>>>" in llm.seen[-1]


@pytest.mark.asyncio
async def test_read_in_parts_and_replace_modes(world):
    _uploads, caps, _ = world
    await caps["document.create"]({"name": "long.txt", "content": "abcdefghij" * 10}, user_id="u1")
    a = await caps["document.read"]({"name": "long.txt", "max_chars": 30}, user_id="u1")
    assert a["returned"] == 30 and a["truncated"] and a["total_chars"] == 101
    b = await caps["document.read"]({"name": "long.txt", "offset": 30, "max_chars": 30}, user_id="u1")
    assert b["text"][0] == "a" and b["offset"] == 30
    r = await caps["document.write"](
        {"name": "long.txt", "mode": "replace_text", "find": "abc", "replace_with": "X"}, user_id="u1"
    )
    assert r["replacements"] == 10
    with pytest.raises(ValueError, match="not found"):
        await caps["document.write"](
            {"name": "long.txt", "mode": "replace_text", "find": "zzz", "replace_with": "y"}, user_id="u1"
        )
    await caps["document.write"]({"name": "long.txt", "mode": "replace", "content": "fresh"}, user_id="u1")
    assert (await caps["document.read"]({"name": "long.txt"}, user_id="u1"))["text"].strip() == "fresh"
    with pytest.raises(ValueError, match="mode must be"):
        await caps["document.write"]({"name": "long.txt", "mode": "explode", "content": "x"}, user_id="u1")


@pytest.mark.asyncio
async def test_json_is_validated_on_create_and_on_every_write(world):
    _uploads, caps, _ = world
    with pytest.raises(ValueError, match="not valid JSON"):
        await caps["document.create"]({"name": "bad.json", "content": "{nope"}, user_id="u1")
    await caps["document.create"]({"name": "ok.json", "content": '{"a": 1}'}, user_id="u1")
    with pytest.raises(ValueError, match="invalid"):
        await caps["document.write"]({"name": "ok.json", "content": "garbage"}, user_id="u1")
    assert (await caps["document.read"]({"name": "ok.json"}, user_id="u1"))["text"].strip() == '{"a": 1}'  # unchanged


# ---- Word ----------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_word_document_create_read_edit_and_tables(world):
    _uploads, caps, llm = world
    made = await caps["document.create"](
        {
            "name": "plan.docx",
            "title": "Trip plan",
            "content": "# Day 1\n\nArrive and rest.\n\n- Pack passport\n- Charger\n\n1. Book cab\n2. Eat",
            "columns": ["Item", "Cost"],
            "rows": [["Hotel", 100], {"Item": "Food", "Cost": 40}],
        },
        user_id="u1",
    )
    assert made["type"] == "docx"
    r = await caps["document.read"]({"name": "plan.docx"}, user_id="u1")
    assert (
        "# Trip plan" in r["text"]
        and "# Day 1" in r["text"]
        and "- Pack passport" in r["text"]
        and "1. Book cab" in r["text"]
    )
    assert "Hotel | 100" in r["text"] and r["tables"] == 1
    t = await caps["document.extract_tables"]({"name": "plan.docx"}, user_id="u1")
    assert t["tables"][0]["columns"] == ["Item", "Cost"] and t["tables"][0]["rows"][1] == ["Food", "40"]
    await caps["document.write"]({"name": "plan.docx", "content": "## Day 2\n\nMuseum."}, user_id="u1")
    ch = await caps["document.write"](
        {"name": "plan.docx", "mode": "replace_text", "find": "Museum", "replace_with": "Gallery"}, user_id="u1"
    )
    assert ch["replacements"] == 1
    after = (await caps["document.read"]({"name": "plan.docx"}, user_id="u1"))["text"]
    assert "Gallery" in after and "Museum" not in after and after.index("Day 2") > after.index("Day 1")
    await caps["document.write"]({"name": "plan.docx", "mode": "replace", "content": "Only this."}, user_id="u1")
    assert (await caps["document.read"]({"name": "plan.docx"}, user_id="u1"))["text"].strip() == "Only this."
    s = await caps["document.summarize"]({"name": "plan.docx"}, user_id="u1")
    assert s["text"] and "Only this." in llm.seen[-1]


@pytest.mark.asyncio
async def test_no_extension_picks_a_sensible_type_and_word_files_are_real(world):
    uploads, caps, _ = world
    a = await caps["document.create"]({"name": "minutes", "content": "Hello"}, user_id="u1")
    b = await caps["document.create"]({"name": "ledger", "columns": ["A"], "rows": [[1]]}, user_id="u1")
    assert (a["name"], b["name"]) == ("minutes.docx", "ledger.xlsx")
    _rec, path = uploads.locate("u1", a["id"])
    assert docx.Document(io.BytesIO(path.read_bytes())).paragraphs[0].text == "Hello"  # opens in real Word tooling


# ---- CSV -----------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_csv_create_append_read_and_query(world):
    _uploads, caps, _ = world
    await caps["document.create"](
        {"name": "log.csv", "columns": ["Date", "Amount", "Note"], "rows": [["2026-12-01", 10, "a, b"]]}, user_id="u1"
    )
    await caps["document.write"](
        {"name": "log.csv", "rows": [{"Date": "2026-12-02", "Amount": 5.5}, ["2026-12-03", 4, "x"]]}, user_id="u1"
    )
    r = await caps["document.read"]({"name": "log.csv"}, user_id="u1")
    assert r["kind"] == "table" and r["sheets"][0]["row_count"] == 3 and r["sheets"][0]["rows"][0][2] == "a, b"
    q = await caps["document.query_table"](
        {"name": "log.csv", "aggregate": [{"column": "Amount", "fn": "sum"}]}, user_id="u1"
    )
    assert q["groups"][0]["sum(Amount)"] == 19.5


@pytest.mark.asyncio
async def test_csv_cells_that_look_like_formulas_are_neutralised(world):
    uploads, caps, _ = world
    made = await caps["document.create"](
        {"name": "x.csv", "columns": ["A"], "rows": [['=HYPERLINK("http://evil","x")'], ["+cmd"], ["@A1"], [-5]]},
        user_id="u1",
    )
    raw = uploads.locate("u1", made["id"])[1].read_text()
    lines = raw.strip().split("\n")[1:]
    assert (
        lines[0].startswith("\"'=") and lines[1] == "'+cmd" and lines[2] == "'@A1" and lines[3] == "-5"
    )  # text guarded, the number untouched


# ---- PDF (read only) -----------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pdf_can_be_read_and_summarized_but_not_created_or_edited(world):
    uploads, caps, llm = world
    up = await uploads.upload("u1", "paper.pdf", MINI_PDF)
    r = await caps["document.read"]({"doc_id": up["id"]}, user_id="u1")
    assert r["type"] == "pdf" and r["pages"] == 1 and "Hello PDF world" in r["text"]
    assert "Hello PDF world" in (await caps["document.read"]({"doc_id": up["id"], "pages": "1"}, user_id="u1"))["text"]
    with pytest.raises(ValueError, match="pages looks like"):
        await caps["document.read"]({"doc_id": up["id"], "pages": "x"}, user_id="u1")
    await caps["document.summarize"]({"doc_id": up["id"]}, user_id="u1")
    assert "Hello PDF world" in llm.seen[-1]
    with pytest.raises(ValueError, match="cannot be edited"):
        await caps["document.write"]({"doc_id": up["id"], "content": "x"}, user_id="u1")
    with pytest.raises(ValueError, match="not created or edited here"):
        await caps["document.create"]({"name": "new.pdf", "content": "x"}, user_id="u1")


@pytest.mark.asyncio
async def test_a_renamed_or_damaged_file_is_refused_plainly(world):
    uploads, caps, _ = world
    bad = await uploads.upload("u1", "broken.docx", b"PK not really a zip")
    with pytest.raises(ValueError, match="not a valid"):
        await caps["document.read"]({"doc_id": bad["id"]}, user_id="u1")
    with pytest.raises(UploadError):
        await uploads.upload("u1", "fake.pdf", b"MZ not a pdf")


# ---- anything else ---------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_any_file_type_can_be_stored_but_programs_cannot(world):
    uploads, caps, _ = world
    blob = await uploads.upload("u1", "photo.jpg", b"\xff\xd8\xff\x00binary")  # stored, listed, downloadable
    r = await caps["document.read"]({"doc_id": blob["id"]}, user_id="u1")
    assert r["kind"] == "binary" and r["type"] == "jpg" and "no reader" in r["note"]
    with pytest.raises(ValueError, match="is not text"):
        await caps["document.summarize"]({"doc_id": blob["id"]}, user_id="u1")
    for name in ("run.exe", "x.sh", "m.xlsm", "evil.bat"):
        with pytest.raises(UploadError, match="not accepted"):
            await uploads.upload("u1", name, b"x")
        with pytest.raises(ValueError, match="programs or scripts"):
            await caps["document.create"]({"name": name, "content": "x"}, user_id="u1")
    with pytest.raises(UploadError, match="extension"):
        await uploads.upload("u1", "noextension", b"x")
    for name, msg in (("deck.pptx", "PowerPoint"), ("pic.png", "Images"), ("a.zip", "Archives")):
        with pytest.raises(ValueError, match=msg):
            await caps["document.create"]({"name": name, "content": "x"}, user_id="u1")
    listed = await caps["document.list"]({}, user_id="u1")
    assert [d["type"] for d in listed["documents"]] == ["jpg"]


@pytest.mark.asyncio
async def test_table_content_for_a_text_type_and_empty_documents(world):
    _uploads, caps, _ = world
    with pytest.raises(ValueError, match="Excel"):
        await caps["document.create"]({"name": "t.md", "columns": ["A"], "rows": [[1]]}, user_id="u1")
    await caps["document.create"]({"name": "empty.txt"}, user_id="u1")  # a blank text file is allowed
    await caps["document.create"]({"name": "blank.docx"}, user_id="u1")
    assert (await caps["document.read"]({"name": "blank.docx"}, user_id="u1"))["text"] == ""


def test_the_registry_is_the_one_place_that_knows_types():
    assert isinstance(F.format_for("DOCX"), F.DocxFormat) and isinstance(F.format_for(".xlsx"), F.XlsxFormat)
    assert (
        F.format_for("anything") is F._GENERIC
        and F.format_for("md").kind == "text"
        and F.format_for("csv").kind == "table"
    )
    assert {"md", "docx", "xlsx", "pdf", "csv", "json"} <= set(F.supported_types())


def test_raw_csv_content_cannot_carry_a_formula(tmp_path):
    """ISS-0183: raw CSV text is parsed and every cell goes through the formula rule; numbers stay numbers."""
    from pai.documents.formats import format_for

    fmt = format_for("csv")
    made = fmt.create({"content": 'a,b\n=cmd|x,-5\n"+SUM(1)",@x\n'}, "csv").decode()
    assert made.splitlines() == ["a,b", "'=cmd|x,-5", "'+SUM(1),'@x"]
    p = tmp_path / "t.csv"
    p.write_text("a,b\n", encoding="utf-8")
    new, _ = fmt.write(p, "csv", {"mode": "append", "content": "=1+1,2"})
    assert new.decode().splitlines()[-1] == "'=1+1,2"
