"""ISS-0180: deleting an account purges that user's memory in every layer and leaves other users' memory alone."""

import pytest_asyncio

from pai.config.models.memory import MemoryConfig, MemorySafetyConfig
from pai.memory.manager import MemoryManager
from pai.memory.procedural import ProcedureStep


class _Bus:
    async def publish(self, *args, **kwargs):
        return None


class _Vector:
    def __init__(self):
        self.docs = {"a": {"user_id": "u1"}, "b": {"user_id": "u2"}}

    async def initialize(self): ...
    async def shutdown(self): ...

    async def delete_by_metadata(self, where):
        uid = where["user_id"]["$eq"]
        gone = [k for k, v in self.docs.items() if v["user_id"] == uid]
        for k in gone:
            del self.docs[k]
        return len(gone)


class _Graph:
    def __init__(self):
        self.forgotten = []

    async def initialize(self): ...
    async def close(self): ...

    async def forget_user(self, user_id):
        self.forgotten.append(user_id)
        return True


@pytest_asyncio.fixture
async def mm(tmp_path):
    cfg = MemoryConfig()
    cfg.long_term.db_url = str(tmp_path / "lt.db")
    cfg.episodic.db_url = str(tmp_path / "ep.db")
    cfg.procedural.path = str(tmp_path / "proc.json")
    cfg.vector_store.enabled = False
    cfg.knowledge_graph.enabled = False
    cfg.safety = MemorySafetyConfig(consolidate_every_n_writes=1000)
    m = MemoryManager(event_bus=_Bus(), config=cfg)
    m.vector_store, m.knowledge_graph = _Vector(), _Graph()
    await m.initialize()
    yield m
    await m.shutdown()


async def test_forget_user_purges_every_layer_for_that_user_only(mm):
    for uid in ("u1", "u2"):
        await mm.short_term.add({"q": uid}, user_id=uid, session_id="s")
        await mm.episodic.add({"q": uid}, user_id=uid, session_id="s")
        await mm.long_term.set_preference("colour", "blue", user_id=uid)
        await mm.procedural.add_workflow(uid, "take a photo", [ProcedureStep(capability="camera.capture")])

    result = await mm.forget_user("u1")

    assert result["short_term"] == 1 and result["episodic"] == 1 and result["long_term"] >= 1
    assert result["procedural"] == 1 and result["vector"] == 1 and result["knowledge_graph"] is True
    assert await mm.short_term.get_recent(5, user_id="u1") == []
    assert await mm.episodic.count("u1") == 0
    assert await mm.long_term.count_preferences("u1") == 0
    assert await mm.procedural.get_workflow("u1", "take a photo") is None
    assert mm.vector_store.docs == {"b": {"user_id": "u2"}}
    # the other user is untouched
    assert len(await mm.short_term.get_recent(5, user_id="u2")) == 1
    assert await mm.episodic.count("u2") == 1
    assert await mm.long_term.count_preferences("u2") == 1
    assert await mm.procedural.get_workflow("u2", "take a photo") is not None
