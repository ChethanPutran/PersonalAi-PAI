"""Notes, document reading and OCR are traced by sizes and counts, never by what is in them."""

import pytest

from pai.documents import formats as F
from pai.documents.ocr import PageInput
from pai.documents.ocr import run as ocr_run
from pai.notes.store import FileNoteStore, NoteError
from pai.observability.decorators import traced
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture
def store():
    before, s = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(s))
    yield s
    set_tracer(before)


def _ends(store):
    return [e for e in store.get_trace("tr") if e.kind == "span.end"]


async def test_note_operations_are_spans_without_title_or_body(store, tmp_path):
    notes = FileNoteStore(str(tmp_path), max_notes=10, max_chars=1000)
    with get_tracer().start_trace("run", trace_id="tr"):
        n = await notes.create("u1", "SECRET-TITLE", "SECRET-BODY text", ["a", "b"])
        await notes.list("u1", query="title", limit=5)
        await notes.update("u1", n["id"], {"body": "SECRET-NEW"})
        await notes.delete("u1", n["id"])
        with pytest.raises(NoteError):
            await notes.get("u1", n["id"])
    ev = _ends(store)
    assert [e.name for e in ev] == ["notes.create", "notes.list", "notes.update", "notes.delete", "notes.get"]
    assert ev[0].attributes == {"storage": "FileNoteStore", "body_chars": len("SECRET-BODY text"), "tag_count": 2}
    assert ev[1].attributes["has_query"] is True and ev[1].attributes["result_count"] == 1
    assert ev[2].attributes["fields"] == ["body"] and ev[4].error
    assert "SECRET" not in repr([e.attributes for e in store.get_trace("tr")])


def test_reading_a_document_is_a_span_with_format_and_size_not_text(store, tmp_path):
    p = tmp_path / "a.txt"
    p.write_text("SECRET-CONTENT " * 50)
    with get_tracer().start_trace("run", trace_id="tr"):
        out = F.format_for("txt").read(p, "txt")
    assert "SECRET-CONTENT" in repr(out)
    (e,) = [e for e in _ends(store) if e.name == "document.format_read"]
    assert e.attributes["format"] == "TextFormat" and e.attributes["size_bytes"] == p.stat().st_size
    assert "SECRET-CONTENT" not in repr([x.attributes for x in store.get_trace("tr")])


class _Engine:
    name = "fake"

    async def recognize(self, data, language):
        return "SECRET-OCR-TEXT"


async def test_ocr_records_pages_by_source_and_characters_only(store):
    inputs = [PageInput(1, text="layer text"), PageInput(2, image=b"x"), PageInput(3, image=b"y")]
    with get_tracer().start_trace("run", trace_id="tr"):
        res = await ocr_run(_Engine(), inputs, "eng")
    assert len(res["pages"]) == 3
    ev = _ends(store)
    (top,) = [e for e in ev if e.name == "document.ocr"]
    assert (
        top.attributes["page_count"] == 3
        and top.attributes["ocr_page_count"] == 2
        and top.attributes["text_layer_page_count"] == 1
    )
    assert [e.attributes["page"] for e in ev if e.name == "document.ocr_page"] == [2, 3]
    assert "SECRET-OCR-TEXT" not in repr([x.attributes for x in store.get_trace("tr")])


def test_traced_never_lets_a_broken_attribute_function_break_the_call(store):
    @traced("demo.op", attrs=lambda: 1 / 0, result=lambda out: {"n": out["missing"]})
    def op():
        return {"ok": 1}

    with get_tracer().start_trace("run", trace_id="tr"):
        assert op() == {"ok": 1}
    assert [e.name for e in _ends(store)] == ["demo.op"]
