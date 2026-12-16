"""Chat sessions list: each session's preview line is its newest message, one plain line, short, the caller's own."""

import pytest

from pai.api.routes import chat as chat_routes
from pai.storage.models import UserModel
from pai.storage.repositories.chat import ChatRepository

LONG = "Measured the folders in /var/log: journal is 1.2 GB, nginx 300 MB and the rest is small enough to keep as is"


async def seed(sf):
    async with sf() as s:
        for uid in ("alice", "bob"):
            s.add(UserModel(id=uid, email=f"{uid}@x.io", hashed_password="x"))
        await s.commit()
    async with sf() as db:
        repo = ChatRepository(db)
        await repo.get_or_create_session("alice", "a1", title="Logs")
        await repo.append_message("a1", "user", "How big are my logs?")
        await repo.append_message("a1", "assistant", f"\n\n  {LONG}\n\nSecond paragraph.")
        await repo.get_or_create_session("alice", "a2", title="Empty")
        await repo.get_or_create_session("bob", "b1", title="Bob")
        await repo.append_message("b1", "user", "bob's   private\tnote")
        await db.commit()


@pytest.mark.asyncio
async def test_preview_is_the_newest_message_first_line_collapsed_and_cut_on_a_word(session_factory):
    await seed(session_factory)
    async with session_factory() as db:
        sessions = await chat_routes.list_sessions(limit=50, offset=0, user_id="alice", db_session=db)
    by_id = {s.id: s for s in sessions}
    assert set(by_id) == {"a1", "a2"}  # bob's session is not listed
    preview = by_id["a1"].preview
    assert preview is not None and preview.endswith("…") and len(preview) <= 100
    assert LONG.startswith(preview[:-1]) and LONG[len(preview) - 1] == " "  # whole words only
    assert "Second paragraph" not in preview
    assert by_id["a2"].preview is None  # no message yet


@pytest.mark.asyncio
async def test_preview_is_read_only_from_the_callers_own_sessions(session_factory):
    await seed(session_factory)
    async with session_factory() as db:
        repo = ChatRepository(db)
        heads = await repo.last_message_heads("alice", ["a1", "b1"])
        assert set(heads) == {"a1"}  # bob's session id is never read for alice
        assert await repo.last_message_heads("alice", []) == {}
        bob = await chat_routes.list_sessions(limit=50, offset=0, user_id="bob", db_session=db)
    assert [(s.id, s.preview) for s in bob] == [("b1", "bob's private note")]


def test_preview_of_short_blank_and_unbroken_text():
    assert chat_routes._preview("  hello\n world ") == "hello"
    assert chat_routes._preview(" \n\t") is None
    word = "x" * 150
    assert chat_routes._preview(word) == "x" * 99 + "…"


@pytest.mark.asyncio
async def test_an_attachment_stored_before_sizes_were_recorded_reads_back_with_a_null_size(session_factory):
    await seed(session_factory)
    async with session_factory() as db:
        repo = ChatRepository(db)
        old = {"id": "doc_1", "name": "a.txt", "truncated": False}
        new = {**old, "id": "doc_2", "size": 42}
        await repo.append_message("a1", "user", "see files", metadata={"attachments": [old, new]})
        await db.commit()
        detail = await chat_routes.get_session("a1", user_id="alice", db_session=db)
    attached = next(m for m in detail.messages if m.content == "see files").attachments
    assert [a["size"] for a in attached] == [None, 42]
