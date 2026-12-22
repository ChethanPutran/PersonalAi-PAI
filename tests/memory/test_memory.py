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
    await stm.add({"msg": "three"}, user_id="u1")  # the buffer holds 2: "one" is dropped
    mine = await stm.get_recent(10, user_id="u1")
    assert sorted(r.content["msg"] for r in mine) == ["three", "two"]
    assert await stm.get_recent(10, user_id="u2") == []  # another user sees nothing
    with pytest.raises(ValueError):
        await stm.get_recent(10, user_id=None)  # a missing id never widens the read
    await stm.clear()
    assert await stm.get_recent(10, user_id="u1") == []


async def test_long_term_memory_stores_preferences_per_user(tmp_path):
    ltm = LongTermMemory(LongTermMemoryConfig(db_url=f"sqlite+aiosqlite:///{tmp_path / 'long.db'}"))
    await ltm.initialize()
    try:
        await ltm.set_preference("theme", "dark", user_id="u1")
        assert await ltm.get_preference("theme", user_id="u1") == "dark"
        assert await ltm.get_preference("theme", default="light", user_id="u2") == "light"  # not u1's
        await ltm.set_preference("theme", "blue", user_id="u1")  # an update, not a duplicate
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
        await vs.add_document("This is a test document about camera photos", {"source": "test", "user_id": "u1"})
        with pytest.raises(ValueError):
            await vs.search("camera photos")  # ISS-0059: no user, no search
        results = await vs.search("camera photos", where={"user_id": {"$eq": "u1"}})
    except (
        ImportError,
        OSError,
        ConnectionError,
    ) as exc:  # the embedding model may need a download this machine cannot do
        pytest.skip(f"vector store backend unavailable here: {type(exc).__name__}: {exc}")
    finally:
        await vs.shutdown()
    assert len(results) >= 1


async def test_two_users_can_write_the_same_preference_key(tmp_path):
    ltm = LongTermMemory(LongTermMemoryConfig(db_url=f"sqlite+aiosqlite:///{tmp_path / 'long.db'}"))
    await ltm.initialize()
    await ltm.set_preference("theme", "dark", user_id="a")
    await ltm.set_preference("theme", "light", user_id="b")
    assert (await ltm.get_preference_record("theme", user_id="a")).content == "dark"
    assert (await ltm.get_preference_record("theme", user_id="b")).content == "light"
    await ltm.set_preference("theme", "blue", user_id="a")  # update, not a duplicate
    assert (await ltm.get_preference_record("theme", user_id="a")).content == "blue"
    await ltm.shutdown()


async def test_long_term_retrieve_requires_a_user(tmp_path):
    """ISS-0059: no user, no read (it used to return every user's rows)."""
    ltm = LongTermMemory(LongTermMemoryConfig(db_url=f"sqlite+aiosqlite:///{tmp_path / 'long.db'}"))
    await ltm.initialize()
    try:
        await ltm.set_preference("theme", "dark", user_id="a")
        with pytest.raises(ValueError):
            await ltm.retrieve({"key_prefix": ""})
        assert len(await ltm.retrieve({"key_prefix": "", "user_id": "a"})) >= 1
    finally:
        await ltm.shutdown()


async def test_legacy_global_unique_key_is_migrated_and_idempotent(tmp_path):
    import aiosqlite

    path = tmp_path / "old.db"
    async with aiosqlite.connect(path) as c:
        await c.execute(
            "CREATE TABLE memories (id TEXT PRIMARY KEY, key TEXT NOT NULL UNIQUE, value TEXT NOT NULL, "
            "user_id TEXT, importance REAL NOT NULL DEFAULT 0.5, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}')"
        )
        await c.execute(
            "INSERT INTO memories VALUES ('1','theme','\"dark\"','a',0.8,'2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00','{}')"
        )
        await c.commit()
    for _ in range(2):  # second start: nothing to migrate
        ltm = LongTermMemory(LongTermMemoryConfig(db_url=f"sqlite+aiosqlite:///{path}"))
        await ltm.initialize()
        await ltm.set_preference("theme", "light", user_id="b")
        assert (await ltm.get_preference_record("theme", user_id="a")).content == "dark"
        assert (await ltm.get_preference_record("theme", user_id="b")).content == "light"
        await ltm.shutdown()
