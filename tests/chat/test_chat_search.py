"""Chat search: titles and message text, case-insensitive, only the caller's own conversations."""

import pytest

from pai.storage.models import UserModel
from pai.storage.repositories.chat import ChatRepository


async def seed(sf):
    async with sf() as s:
        for uid in ("alice", "bob"):
            s.add(UserModel(id=uid, email=f"{uid}@x.io", hashed_password="x"))
        await s.commit()
    async with sf() as db:
        await write(ChatRepository(db), db)
    return ChatRepository(session_factory=sf)


async def write(repo, db):
    await repo.get_or_create_session("alice", "a1", title="Trip to Goa")
    await repo.append_message("a1", "user", "Plan my holiday in Goa for December")
    await repo.append_message("a1", "assistant", "Sure. Goa in December is lovely; book the beach hotel early.")
    await repo.get_or_create_session("alice", "a2", title="Budget")
    await repo.append_message("a2", "user", "Track my 100% budget, not 100_000")
    await repo.get_or_create_session("bob", "b1", title="Goa secrets")
    await repo.append_message("b1", "user", "bob's private goa notes")
    await db.commit()


@pytest.mark.asyncio
async def test_finds_by_title_and_by_message_text_case_insensitively(session_factory):
    repo = await seed(session_factory)
    hits = await repo.search("alice", "GOA")
    assert [h["session"].id for h in hits] == ["a1"]
    h = hits[0]
    assert h["title_match"] and h["matches"] == 2
    assert "Goa" in h["snippet"] and h["role"] == "assistant"  # the newest matching message
    only_text = await repo.search("alice", "beach hotel")
    assert (
        [x["session"].id for x in only_text] == ["a1"]
        and not only_text[0]["title_match"]
        and only_text[0]["matches"] == 1
    )
    only_title = await repo.search("alice", "budget")
    assert only_title[0]["title_match"] and only_title[0]["matches"] == 1  # in the title and in a message


@pytest.mark.asyncio
async def test_never_returns_another_users_conversations(session_factory):
    repo = await seed(session_factory)
    assert {h["session"].id for h in await repo.search("alice", "goa")} == {"a1"}
    assert {h["session"].id for h in await repo.search("bob", "goa")} == {"b1"}
    assert await repo.search("bob", "holiday") == []
    assert await repo.search("nobody", "goa") == []


@pytest.mark.asyncio
async def test_wildcards_are_plain_text_and_blank_finds_nothing(session_factory):
    repo = await seed(session_factory)
    assert [h["session"].id for h in await repo.search("alice", "100%")] == ["a2"]
    assert [h["session"].id for h in await repo.search("alice", "100_0")] == ["a2"]
    assert {h["session"].id for h in await repo.search("alice", "%")} == {"a2"}  # a literal percent, not "match all"
    assert await repo.search("alice", "   ") == []
    assert await repo.search("alice", "zzzz-not-there") == []


@pytest.mark.asyncio
async def test_limit_and_newest_first(session_factory):
    repo = await seed(session_factory)
    async with session_factory() as db:
        r = ChatRepository(db)
        await r.get_or_create_session("alice", "a3", title="Goa again")
        await r.append_message("a3", "user", "goa once more")
        await db.commit()
    ids = [h["session"].id for h in await repo.search("alice", "goa")]
    assert ids == ["a3", "a1"]
    assert len(await repo.search("alice", "goa", limit=1)) == 1
