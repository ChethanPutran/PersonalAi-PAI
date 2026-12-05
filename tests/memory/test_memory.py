"""The memory stores used directly (the MemoryManager pipeline is covered in test_memory_pipeline.py).

Every read is per-user: a store never answers without a user id.
"""
import pytest

from pai.config.models.memory import EpisodicMemoryConfig, LongTermMemoryConfig, ShortTermMemoryConfig
from pai.memory.episodic import EpisodicMemory
from pai.memory.long_term import LongTermMemory
from pai.memory.short_term import ShortTermMemory
from pai.memory.vector_store import VectorStore

pytestmark = pytest.mark.asyncio


async def test_short_term_memory_keeps_the_newest_and_is_per_user():
    stm = ShortTermMemory(ShortTermMemoryConfig(size=2))
    await stm.initialize()
    await stm.add({"msg": "one"}, user_id="u1")
    await stm.add({"msg": "two"}, user_id="u1")
    await stm.add({"msg": "three"}, user_id="u1")                       # the buffer holds 2: "one" is dropped
    mine = await stm.get_recent(10, user_id="u1")
    assert sorted(r.content["msg"] for r in mine) == ["three", "two"]
    assert await stm.get_recent(10, user_id="u2") == []                  # another user sees nothing
    with pytest.raises(ValueError):
        await stm.get_recent(10, user_id=None)                           # a missing id never widens the read
    await stm.clear()
    assert await stm.get_recent(10, user_id="u1") == []


async def test_long_term_memory_stores_preferences_per_user(tmp_path):
    ltm = LongTermMemory(LongTermMemoryConfig(db_url=f"sqlite+aiosqlite:///{tmp_path / 'long.db'}"))
    await ltm.initialize()
    try:
        await ltm.set_preference("theme", "dark", user_id="u1")
        assert await ltm.get_preference("theme", user_id="u1") == "dark"
        assert await ltm.get_preference("theme", default="light", user_id="u2") == "light"     # not u1's
        await ltm.set_preference("theme", "blue", user_id="u1")                                # an update, not a duplicate
        assert await ltm.get_preference("theme", user_id="u1") == "blue"
        assert await ltm.count_preferences("u1") == 1
        with pytest.raises(ValueError):
            await ltm.set_preference("", "x", user_id="u1")
    finally:
        await ltm.shutdown()


async def test_episodic_memory_searches_one_users_episodes(tmp_path):
    ep = EpisodicMemory(EpisodicMemoryConfig(db_url=f"sqlite+aiosqlite:///{tmp_path / 'episodic.db'}"))
    await ep.initialize()
    try:
        await ep.add({"event": "user logged in"}, user_id="u1", session_id="s1")
        await ep.add({"event": "user logged in elsewhere"}, user_id="u2", session_id="s2")
        found = await ep.search_text("logged", limit=5, user_id="u1")
        assert [r.content["event"] for r in found] == ["user logged in"]
        assert await ep.count("u1") == 1
        with pytest.raises(ValueError):
            await ep.search_text("logged", user_id=None)
    finally:
        await ep.shutdown()


async def test_vector_store_adds_and_finds_a_document(tmp_path):
    vs = VectorStore(persistence_path=str(tmp_path), collection_name="t", embedding_model="all-MiniLM-L6-v2")
    try:
        await vs.initialize()
        await vs.add_document("This is a test document about camera photos", {"source": "test"})
        results = await vs.search("camera photos")
    except (ImportError, OSError, ConnectionError) as exc:      # the embedding model may need a download this machine cannot do
        pytest.skip(f"vector store backend unavailable here: {type(exc).__name__}: {exc}")
    finally:
        await vs.shutdown()
    assert len(results) >= 1
