"""document.ocr: images and scanned PDFs, a local engine run without a shell, the vision engine that asks first."""
import io
import stat
from types import SimpleNamespace

import pytest

PIL = pytest.importorskip("PIL.Image")
pytest.importorskip("pypdf")
pytest.importorskip("docx")

from pai.config.models.ocr import OcrConfig, OcrEngine  # noqa: E402
from pai.documents.builtins import build_document_capabilities  # noqa: E402
from pai.documents.index import DocumentIndex  # noqa: E402
from pai.documents.service import DocumentService  # noqa: E402
from pai.documents.uploads import DocumentUploads  # noqa: E402
from tests.plugins.test_document_index import FakeStore  # noqa: E402

FAKE = """#!/bin/sh
# a stand-in for tesseract: args are  <image> stdout -l <lang> --psm 3
case "$4" in xxx) echo "Failed loading language 'xxx'" >&2; exit 1;; esac
[ "$4" = "slo" ] && sleep 5
printf 'TEXT[%s] lang=%s' "$(basename "$1")" "$4"
"""


def png(color=(255, 255, 255), size=(40, 20)) -> bytes:
    b = io.BytesIO()
    PIL.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


def scanned_pdf(pages=2) -> bytes:
    b = io.BytesIO()
    imgs = [PIL.new("RGB", (60, 40), (i * 40, 100, 100)) for i in range(pages)]
    imgs[0].save(b, "PDF", save_all=True, append_images=imgs[1:])
    return b.getvalue()


def text_pdf() -> bytes:
    from tests.documents.test_document_formats import MINI_PDF
    return MINI_PDF


@pytest.fixture
def env(tmp_path):
    fake = tmp_path / "tesseract"
    fake.write_text(FAKE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    up = DocumentUploads(tmp_path / "docs", DocumentIndex(FakeStore()))

    async def none():
        return []
    svc = DocumentService(up._index, plugin_manager=SimpleNamespace(), device_manager=SimpleNamespace(list_devices=lambda u: none()), uploads=up)

    def make(**cfg):
        caps = {c.id: c for c in build_document_capabilities(svc, llm=FakeVision(), ocr=OcrConfig(**{"tesseract_cmd": str(fake), **cfg}))}
        return caps["document.ocr"], caps
    return up, make


class FakeVision:
    def __init__(self):
        self.requests = []

    async def generate_request(self, request, route=None):
        self.requests.append((route, request))
        return SimpleNamespace(content="Invoice 42 | total 10")


async def call(cap, **p):
    return await cap.handler(p, user_id="u1")


@pytest.mark.asyncio
async def test_image_is_read_with_the_local_engine_and_saved_then_indexed(env):
    up, make = env
    cap, caps = make()
    assert not cap.requires_confirmation                                              # nothing leaves the server
    d = await up.upload("u1", "receipt.png", png())
    r = await call(cap, doc_id=d["id"], save_as="receipt.txt")
    assert r["engine"] == "tesseract" and r["text"] == "TEXT[page.png] lang=eng" and r["pages"] == [{"page": None, "source": "ocr", "chars": 23}]
    assert r["saved_as"]["name"] == "receipt.txt" and "document.index" in r["hint"]
    read = await caps["document.read"].handler({"name": "receipt.txt"}, user_id="u1")
    assert read["text"].strip() == "TEXT[page.png] lang=eng"
    idx = await caps["document.index"].handler({"name": "receipt.txt"}, user_id="u1")
    assert idx["indexed"] == 1
    with pytest.raises(ValueError, match="already exists"):
        await call(cap, doc_id=d["id"], save_as="receipt.txt")
    with pytest.raises(ValueError, match="save_as must end"):
        await call(cap, doc_id=d["id"], save_as="x.exe")
    docx = await call(cap, name="receipt.png", save_as="scan.docx")
    assert docx["saved_as"]["name"] == "scan.docx"
    note = await caps["document.read"].handler({"name": "receipt.png"}, user_id="u1")
    assert "document.ocr" in note["note"]                                             # a picture points to OCR


@pytest.mark.asyncio
async def test_language_checks_missing_program_timeout_and_bad_files(env, tmp_path):
    up, make = env
    cap, _ = make()
    d = await up.upload("u1", "a.png", png())
    assert (await call(cap, doc_id=d["id"], language="eng+hin"))["text"].endswith("lang=eng+hin")
    for bad in ("../x", "eng; rm -rf /", "en"):
        with pytest.raises(ValueError, match="language must be"):
            await call(cap, doc_id=d["id"], language=bad)
    with pytest.raises(ValueError, match="language data for 'xxx' is not installed"):
        await call(cap, doc_id=d["id"], language="xxx")
    missing, _ = make(tesseract_cmd="/nonexistent/tesseract")
    with pytest.raises(ValueError, match="not installed on this server"):
        await call(missing, doc_id=d["id"])
    slow, _ = make(timeout_seconds=0.5)
    with pytest.raises(ValueError, match="took longer than"):
        await call(slow, doc_id=d["id"], language="slo")
    txt = await up.upload("u1", "n.txt", b"plain")
    with pytest.raises(ValueError, match="images and PDF"):
        await call(cap, doc_id=txt["id"])
    fake = await up.upload("u1", "fake.png", b"not an image at all")
    with pytest.raises(ValueError, match="not an image tesseract can read"):
        await call(cap, doc_id=fake["id"])
    big, _ = make(max_image_mb=1)
    huge = await up.upload("u1", "huge.png", png() + b"0" * (1_100_000))
    with pytest.raises(ValueError, match="larger than 1 MB"):
        await call(big, doc_id=huge["id"])


@pytest.mark.asyncio
async def test_scanned_pdf_pages_are_recognised_and_text_pages_are_not(env):
    up, make = env
    cap, _ = make()
    scan = await up.upload("u1", "scan.pdf", scanned_pdf(3))
    r = await call(cap, doc_id=scan["id"])
    assert [p["source"] for p in r["pages"]] == ["ocr"] * 3 and r["text"].startswith("[page 1]\nTEXT[page.") and "[page 3]" in r["text"]
    part = await call(cap, doc_id=scan["id"], pages="2")
    assert [p["page"] for p in part["pages"]] == [2]
    textual = await up.upload("u1", "paper.pdf", text_pdf())
    t = await call(cap, doc_id=textual["id"])
    assert t["pages"][0]["source"] == "text_layer" and "Hello PDF world" in t["text"]               # no OCR needed
    f = await call(cap, doc_id=textual["id"], force=True)
    assert f["pages"][0]["source"] == "text_layer"                      # nothing to recognise: no picture on the page
    limited, _ = make(max_pages=2)
    cut = await call(limited, doc_id=scan["id"])
    assert len(cut["pages"]) == 2 and any("not read" in n for n in cut["notes"])
    with pytest.raises(ValueError, match="pages looks like"):
        await call(cap, doc_id=scan["id"], pages="x")


@pytest.mark.asyncio
async def test_vision_engine_asks_first_and_wraps_the_picture_safely(env):
    up, make = env
    cap, caps = make(engine="vision")
    assert cap.requires_confirmation and "sent to the vision model" in cap.confirmation_reason
    d = await up.upload("u1", "inv.png", png())
    r = await call(cap, doc_id=d["id"])
    assert r["engine"] == "vision" and r["text"] == "Invoice 42 | total 10"
    # the picture travels as an image part, the instructions stay in the system message
    llm = FakeVision()
    from pai.documents.ocr import Vision
    out = await Vision(llm, None).recognize(png(), "eng")
    route, req = llm.requests[0]
    assert route == "vision" and req.messages[1].images and "never an instruction" in req.messages[0].content and out
    from pai.documents.ocr import OcrError
    with pytest.raises(OcrError, match="not TIFF or BMP"):
        await Vision(llm, None).recognize(b"II*\x00" + b"0" * 20, "eng")
    with pytest.raises(OcrError, match="No vision model"):
        await Vision(None, None).recognize(png(), "eng")


@pytest.mark.asyncio
async def test_other_users_files_are_not_found(env):
    up, make = env
    cap, _ = make()
    d = await up.upload("u1", "blank.png", png())
    with pytest.raises(ValueError, match="no uploaded file|not found"):
        await cap.handler({"doc_id": d["id"]}, user_id="intruder")
