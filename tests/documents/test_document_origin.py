"""A document PAI made says so, and from which chat, until that chat is deleted (PAI-ORCH-047, section 6)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pai.documents.index import DocumentIndex
from pai.documents.service import DocumentService
from pai.documents.tools import KEPT_IN_DOCUMENTS, build_tools
from pai.documents.uploads import DocumentUploads, origin_of
from tests.plugins.test_document_index import FakeStore

AMY = "amy"
CHAT = SimpleNamespace(session_id="s1")


@pytest.fixture
def uploads(tmp_path: Path) -> DocumentUploads:
    """An empty store."""
    return DocumentUploads(tmp_path / "docs", DocumentIndex(FakeStore()))


async def _create(uploads: DocumentUploads, **given: Any) -> dict[str, Any]:
    index = DocumentIndex(FakeStore())
    (create,) = (
        tool
        for tool in build_tools(DocumentService(index, None, None, uploads=uploads))
        if tool.id == "document.create"
    )
    made = await create.handler({"name": "report.txt", "content": "x", **given}, user_id=AMY, task=CHAT)
    assert isinstance(made, dict)
    return made


async def test_what_pai_made_is_marked_and_an_upload_is_not(uploads: DocumentUploads) -> None:
    made = await _create(uploads)
    mine = await uploads.upload(AMY, "mine.txt", b"x")
    assert made["note"].startswith(KEPT_IN_DOCUMENTS)
    shown = uploads.get(AMY, made["id"])
    assert (shown["made_by_pai"], shown["session_id"]) == (True, "s1")
    assert (mine["made_by_pai"], mine["session_id"]) == (False, None)


async def test_a_second_report_gets_a_number_only_when_asked_for(uploads: DocumentUploads) -> None:
    await _create(uploads)
    with pytest.raises(ValueError, match="already have a file"):
        await _create(uploads)
    assert [(await _create(uploads, if_exists="number"))["name"] for _ in range(2)] == [
        "report (2).txt",
        "report (3).txt",
    ]


async def test_the_file_stays_when_its_chat_is_deleted(uploads: DocumentUploads, tmp_path: Path) -> None:
    made = await _create(uploads)
    other = await uploads.upload("bob", "b.txt", b"x", origin=origin_of(CHAT))
    assert uploads.forget_session(AMY, "s1") == 1
    assert uploads.forget_session(AMY, "s1") == 0
    again = DocumentUploads(tmp_path / "docs", DocumentIndex(FakeStore()))  # as it is on the disk
    shown = again.get(AMY, made["id"])
    assert (shown["made_by_pai"], shown["session_id"]) == (True, None)
    assert again.get("bob", other["id"])["session_id"] == "s1"
