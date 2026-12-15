"""Declared output shapes of the document capabilities are promises the planner relies on: run the real handlers on
text and csv files (no optional libraries needed) and validate each result against its shape."""

from types import SimpleNamespace

import jsonschema
import pytest

from pai.documents.handlers import OUTPUTS, build_document_capabilities
from pai.documents.index import DocumentIndex
from pai.documents.service import DocumentService
from pai.documents.uploads import DocumentUploads
from pai.generation.service import Media
from tests.plugins.test_document_index import FakeStore


class FakeLLM:
    async def generate_request(self, request, route=None):
        return SimpleNamespace(content="A short summary.", model="m")


class FakeGen:
    async def image(self, user_id, prompt, size=None):
        return Media(b"\x89PNG\r\n\x1a\n....", "png", "image/png", "image", "m", {"size": "1024x1024"})

    async def audio(self, user_id, text, voice=None, style=None):
        return Media(b"ID3\x00\x00....", "mp3", "audio/mpeg", "audio", "m", {"chars": len(text)})

    async def video(self, user_id, prompt, seconds=None, size=None):
        return Media(b"\x00\x00\x00\x18ftypmp42", "mp4", "video/mp4", "video", "m", {"seconds": seconds})


async def _none():
    return []


@pytest.mark.asyncio
async def test_every_document_capability_returns_what_its_declared_output_says(tmp_path):
    idx = DocumentIndex(FakeStore())
    up = DocumentUploads(tmp_path / "docs", idx)
    svc = DocumentService(
        idx,
        plugin_manager=SimpleNamespace(),
        device_manager=SimpleNamespace(list_devices=lambda u: _none()),
        uploads=up,
    )
    caps = {c.id: c for c in build_document_capabilities(svc, llm=FakeLLM(), generation=FakeGen())}
    assert set(OUTPUTS) <= set(caps) and all(caps[i].output == OUTPUTS[i] for i in OUTPUTS)

    async def run(cap_id, **params):
        out = await caps[cap_id].handler(params, user_id="u1")
        jsonschema.validate(out, caps[cap_id].output)
        return out

    await up.upload("u1", "data.csv", b"name,amount\nann,10\nbob,20\n")
    made = await run("document.create", name="notes.txt", content="hello world about passports")
    await run("document.list")
    await run("document.search", query="passports")
    await run("document.read", name="notes.txt")
    await run("document.parse", name="notes.txt")
    await run("document.write", name="notes.txt", operation="append", content=" more")
    await run("document.summarize", name="notes.txt")
    await run("document.extract_tables", name="data.csv")
    await run("document.query_table", name="data.csv", aggregate=[{"op": "sum", "column": "amount"}])
    await run("document.index", doc_id=made["id"])
    await run("document.ask", question="what is it about?")
    await run("document.unindex", doc_id=made["id"])
    await run("document.generate_image", prompt="a cat")
    await run("document.generate_audio", text="hello")
    await run("document.generate_video", prompt="a cat")
