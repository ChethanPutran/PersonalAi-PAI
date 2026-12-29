"""PAI-MEM-012: deleting a chat takes back everything it left in memory, and only that."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import chromadb
import pytest
import pytest_asyncio
from chromadb import Documents, EmbeddingFunction, Embeddings

from pai.config.models.memory import MemoryConfig, MemorySafetyConfig
from pai.memory.manager import MemoryManager
from pai.memory.sources import SOURCES_KEY
from pai.memory.vector_store import VectorStore


class _Bus:
    async def publish(self, *args: Any, **kwargs: Any) -> None:
        return None


class _Embedder(EmbeddingFunction[Documents]):
    """Letter counts: real Chroma without a model download."""

    def __init__(self) -> None: ...

    def __call__(self, input: Documents) -> Embeddings:
        return [[float(text.count(c)) + 0.1 for c in "aeiou"] for text in input]  # type: ignore[misc]


async def _no_model() -> None:
    return None


class _Graph:
    """Nodes with the sessions that named them, as the real graph keeps them."""

    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.up = True

    async def initialize(self) -> None: ...
    async def close(self) -> None: ...

    async def add_entity(
        self, label: str, node_id: str, props: dict[str, Any] | None = None, *, session_id: str | None = None
    ) -> bool:
        if not self.up:
            return False
        node = self.nodes.setdefault(node_id, {"id": node_id, "label": label, "sessions": []})
        node.update(props or {})
        if session_id is not None and session_id not in node["sessions"]:
            node["sessions"].append(session_id)
        return True

    async def add_relationship(self, *args: Any, **kwargs: Any) -> bool:
        return self.up

    async def forget_session(self, user_id: str, session_id: str) -> bool:
        if not self.up:
            return False
        for node_id, node in list(self.nodes.items()):
            if node["user_id"] == user_id and session_id in node["sessions"]:
                node["sessions"].remove(session_id)
                if not node["sessions"]:
                    del self.nodes[node_id]
        return True

    async def fact_nodes(self, user_id: str) -> list[dict[str, Any]]:
        return [n for n in self.nodes.values() if n["user_id"] == user_id and "key" in n]

    async def nodes_without_session(self, user_id: str) -> list[dict[str, Any]]:
        return [n for n in self.nodes.values() if n["user_id"] == user_id and n["sessions"] == ["legacy"]]

    async def delete_nodes(self, user_id: str, node_ids: list[str]) -> bool:
        for node_id in node_ids:
            self.nodes.pop(node_id, None)
        return True


@pytest_asyncio.fixture
async def mm(tmp_path: Path) -> AsyncIterator[MemoryManager]:
    cfg = MemoryConfig()
    cfg.long_term.db_url = str(tmp_path / "lt.db")
    cfg.episodic.db_url = str(tmp_path / "ep.db")
    cfg.procedural.path = str(tmp_path / "proc.json")
    cfg.vector_store.enabled = False
    cfg.knowledge_graph.enabled = False
    cfg.safety = MemorySafetyConfig(consolidate_every_n_writes=1000)
    memory = MemoryManager(event_bus=_Bus(), config=cfg)  # type: ignore[arg-type]
    store = memory.vector_store = VectorStore(str(tmp_path / "chroma"), "forget", "none")
    memory.knowledge_graph = _Graph()  # type: ignore[assignment]
    await memory.initialize()
    store.collection = chromadb.PersistentClient(str(tmp_path / "index")).create_collection(
        "forget", embedding_function=_Embedder()
    )
    store._ensure_embedder = _no_model  # type: ignore[method-assign]
    yield memory
    await memory.shutdown()


async def _say(memory: MemoryManager, text: str, session: str, user: str = "u1", capability: str = "") -> None:
    result: dict[str, Any] = {"status": "completed", "results": []}
    if capability:
        result["results"] = [{"capability": capability, "status": "completed", "output": {"ok": True}}]
    await memory.store_interaction(text, result, user_id=user, session_id=session, request_id=f"r-{session}")


async def _facts(memory: MemoryManager, user: str = "u1") -> dict[str, Any]:
    return {str(r.key): r.content for r in await memory.long_term.all_for_user(user)}


def _index_text(memory: MemoryManager) -> str:
    return json.dumps(memory.vector_store.collection.get())  # type: ignore[union-attr]


async def test_everything_a_chat_left_goes_and_other_chats_and_users_stay(mm: MemoryManager) -> None:
    await _say(mm, "My name is Alice.", "s1", capability="camera.capture")
    await _say(mm, "I like jazz.", "s2", capability="notes.create")
    await _say(mm, "My name is Bob.", "s1b", user="u2")

    result = await mm.forget_session("u1", "s1")

    assert -1 not in result.values(), result
    assert await _facts(mm) == {k: v for k, v in (await _facts(mm)).items() if "jazz" in str(v).lower()} != {}
    assert await mm.episodic.for_session("u1", "s1") == [] and len(await mm.episodic.for_session("u1", "s2")) == 1
    assert "Alice" not in _index_text(mm) and "jazz" in _index_text(mm) and "Bob" in _index_text(mm)
    assert "Alice" not in json.dumps(mm.knowledge_graph.nodes)  # type: ignore[union-attr]
    assert list(mm.procedural.data.users["u1"]) == ["i like jazz."]
    assert "Bob" in (await _facts(mm, "u2")).values()
    assert [r.session_id for r in await mm.short_term.get_recent(10, user_id="u1")] == ["s2"]


async def test_a_fact_two_chats_stated_goes_back_to_what_the_other_one_said(mm: MemoryManager) -> None:
    await _say(mm, "My name is Alice.", "s1")
    await _say(mm, "My name is Alicia.", "s2")
    [key] = await _facts(mm)
    record = (await mm.long_term.all_for_user("u1"))[0]
    assert [s["session_id"] for s in record.metadata[SOURCES_KEY]] == ["s1", "s2"]

    await mm.forget_session("u1", "s2")
    assert await _facts(mm) == {key: "Alice"}
    assert "Alicia" not in _index_text(mm) and "Alicia" not in json.dumps(mm.knowledge_graph.nodes)  # type: ignore[union-attr]
    assert "Alicia" not in json.dumps((await mm.long_term.all_for_user("u1"))[0].metadata)

    await mm.forget_session("u1", "s1")
    assert await _facts(mm) == {} and mm.knowledge_graph.nodes.keys() == {"u1"}  # type: ignore[union-attr]


async def test_deleting_the_older_chat_keeps_the_newer_value(mm: MemoryManager) -> None:
    await _say(mm, "My name is Alice.", "s1")
    await _say(mm, "My name is Alicia.", "s2")
    await mm.forget_session("u1", "s1")
    assert list((await _facts(mm)).values()) == ["Alicia"]
    assert "Alice" not in json.dumps((await mm.long_term.all_for_user("u1"))[0].metadata)


async def test_a_fact_older_than_the_feature_is_matched_by_its_evidence(mm: MemoryManager) -> None:
    await _say(mm, "My name is Alice.", "s1")
    await _say(mm, "I like jazz.", "s2")
    for record in await mm.long_term.all_for_user("u1"):  # as they were stored before
        record.metadata.pop(SOURCES_KEY)
        await mm.long_term.set_preference(str(record.key), record.content, user_id="u1", metadata=record.metadata)

    await mm.forget_session("u1", "s1")
    assert [str(v).lower() for v in (await _facts(mm)).values()] == ["jazz"]


async def test_a_value_set_outside_any_chat_survives_the_chat_that_changed_it(mm: MemoryManager) -> None:
    await mm.long_term.set_preference("name", "Alice", user_id="u1", metadata={"kind": "profile", "source": "user"})
    await _say(mm, "My name is Alicia.", "s1")
    await mm.forget_session("u1", "s1")
    assert (await _facts(mm)).get("name") == "Alice"


async def test_a_procedure_keeps_only_the_other_chats_runs(mm: MemoryManager) -> None:
    await _say(mm, "take a photo now", "s1", capability="camera.capture")
    await _say(mm, "take a photo now", "s2", capability="camera.capture")
    await mm.forget_session("u1", "s1")
    [workflow] = mm.procedural.data.users["u1"].values()
    assert workflow.successes == 1 and [s.session_id for s in workflow.sources] == ["s2"]
    await mm.forget_session("u1", "s2")
    assert mm.procedural.data.users["u1"] == {}


async def test_a_turn_still_being_processed_leaves_nothing_after_the_deletion(mm: MemoryManager) -> None:
    class SlowCurator:
        async def curate(self, *args: Any, **kwargs: Any) -> None:
            await mm.forget_session("u1", "s1")  # the user deletes the chat while the model reads the turn

    mm.curator = SlowCurator()  # type: ignore[assignment]
    await _say(mm, "My name is Alice.", "s1", capability="camera.capture")
    assert await _facts(mm) == {} and await mm.episodic.for_session("u1", "s1") == []
    assert mm.procedural.data.users.get("u1", {}) == {} and "Alice" not in _index_text(mm)


async def test_a_graph_that_is_down_is_reported_and_put_right_by_the_next_try(mm: MemoryManager) -> None:
    await _say(mm, "My name is Alice.", "s1")
    await _say(mm, "My name is Alicia.", "s2")
    graph: Any = mm.knowledge_graph
    graph.up = False
    assert (await mm.forget_session("u1", "s2"))["knowledge_graph"] == -1
    assert "Alicia" in json.dumps(graph.nodes)
    graph.up = True
    assert (await mm.forget_session("u1", "s2"))["knowledge_graph"] >= 0
    assert "Alicia" not in json.dumps(graph.nodes) and "Alice" in json.dumps(graph.nodes)


@pytest.mark.parametrize(("user", "session"), [("", "s"), ("u", "")])
async def test_a_missing_id_is_refused(mm: MemoryManager, user: str, session: str) -> None:
    with pytest.raises(ValueError, match="required"):
        await mm.forget_session(user, session)
