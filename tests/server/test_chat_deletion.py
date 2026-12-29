"""DELETE /chat/sessions/{id} on the REAL app (PAI-API-009): nothing the chat left is in any store or file afterwards.

Every place is given a marker word through its own store, so the check does not depend on a list of tables: the word
must be gone from the whole database and from every file the server wrote (the server's log files excepted).
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.chat_deletion.service import SETTLE
from pai.memory.vector_store import VectorStore
from pai.server.factory import create_application
from pai.storage.models import (
    AgentRunModel,
    AuditEventModel,
    Base,
    ChatMessageModel,
    ChatSessionModel,
    ConsentGrantModel,
    DeletedSessionModel,
    NotificationModel,
    PlanModel,
    PromptRenderModel,
    SessionSummaryModel,
    SkillRunModel,
    TaskAttemptModel,
    TaskModel,
)
from pai_trace.tracer import get_tracer
from tests.server.test_account_and_remote_access_api import add_device, signup

NOW = datetime.now(UTC)


class World:
    """The app, two users and a way to fill a chat's every trace."""

    def __init__(self, client: TestClient, root: Path) -> None:
        self.client, self.root = client, root
        self.context: Any = client.app.state.context  # type: ignore[attr-defined]
        self.alice, self.bob = signup(client, "alice-d@example.com"), signup(client, "bob-d@example.com")

    def run(self, coro: Any) -> Any:
        """Run on the app's own event loop."""

        async def call() -> Any:
            return await coro

        assert self.client.portal is not None
        return self.client.portal.call(call)

    def uid(self, headers: dict[str, str]) -> str:
        payload = headers["Authorization"].split()[1].split(".")[1]
        return str(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"])

    async def fill(self, user_id: str, session: str, word: str) -> None:
        """Leave ``word`` in every place a chat writes to."""
        rid, tid, aid = f"r-{session}", f"t-{session}", f"a-{session}"
        common = {"user_id": user_id, "session_id": session}
        async with self.context.database.sessionmaker.begin() as db:
            db.add(ChatSessionModel(id=session, user_id=user_id, title=word))
            await db.flush()
            db.add_all(
                [
                    ChatMessageModel(
                        id=f"m-{session}", session_id=session, role="user", content=word, metadata_json={}
                    ),
                    SessionSummaryModel(text=word, **common),
                    TaskModel(id=tid, status="completed", created_at=NOW, payload={"goal": word}, **common),
                    TaskAttemptModel(task_id=tid, request_id=rid, user_id=user_id, status="completed", output=word),
                    PlanModel(id=f"p-{session}", goal_id=rid, status="completed", goal=word, tasks=[], **common),
                    PromptRenderModel(
                        prompt_id="p", prompt_version="1", sha256=word, rendered_at=NOW, rendered_length=1, **common
                    ),
                    ConsentGrantModel(
                        id=f"g-{session}",
                        plugin_id="p",
                        capability="c",
                        device_id="d",
                        scope="session",
                        params_preview=[word],
                        expires_at=NOW,
                        granted_by=user_id,
                        **common,
                    ),
                    AgentRunModel(id=aid, name=word, state="completed", **common),
                    SkillRunModel(
                        id=f"k-{session}",
                        skill_id="s",
                        skill_version=1,
                        request_id=rid,
                        parameters={"x": word},
                        status="completed",
                        **common,
                    ),
                    NotificationModel(
                        id=f"n-{session}", user_id=user_id, kind="request", level="info", title=word, request_id=rid
                    ),
                    NotificationModel(
                        id=f"na-{session}", user_id=user_id, kind="agent", level="info", title=word, subject_id=aid
                    ),
                ]
            )
        orchestrator = self.context.orchestrator
        await orchestrator.memory_manager.store_interaction(
            f"My name is {word}.",
            {"status": "completed", "results": [{"capability": "camera.capture", "status": "completed"}]},
            user_id=user_id,
            session_id=session,
            request_id=rid,
        )
        await orchestrator.context_manager.record_interaction(user_id, word, {"message": word}, session_id=session)
        orchestrator.pending_questions.remember(user_id, session, word, word)
        self.context.transfers.artifacts.create(user_id, word.encode(), name=f"{word}.txt", origin={"request_id": rid})
        await self.context.task_events.append(user_id, "task.completed", {"request_id": rid, "text": word})
        self.context.admin.history.append_event("task.completed", {"task_id": tid, "user_id": user_id, "text": word})
        self.context.admin.history.append_dag({"request_id": rid, "user_id": user_id, "goal": word})
        self._trace(rid, user_id=user_id, goal=word)
        self._trace(f"orphan-{session}", goal=word, **common)  # no row knows this request: found by its session
        self._trace(f"agent_{aid}_resumed_1", user_id=user_id, goal=word)
        await asyncio.sleep(2.5)  # the trace writer flushes every 2 s

    @staticmethod
    def _trace(trace_id: str, **attributes: Any) -> None:
        with get_tracer().start_trace("orchestrator.run", trace_id=trace_id, attributes=attributes):
            get_tracer().store.put_blob(trace_id, str(attributes["goal"]) * 50)

    async def tables_with(self, word: str) -> list[str]:
        """The tables where any row holds ``word``."""
        async with self.context.database.sessionmaker() as db:
            return [
                table.name
                for table in Base.metadata.sorted_tables
                if any(word in repr(tuple(row)) for row in await db.execute(select(table)))
            ]

    def places_with(self, word: str) -> list[str]:
        """Every table, file and in-process store that still holds ``word``."""
        found = list(self.run(self.tables_with(word)))
        for path in self.root.rglob("*"):
            # pai.db is read through SQL above: SQLite keeps deleted rows in free pages until they are reused
            if path.is_file() and "logs" not in path.parts and not path.name.startswith("pai.db"):
                if word.lower().encode() in path.read_bytes().lower():
                    found.append(str(path.relative_to(self.root)))
                if word.lower() in path.name.lower():
                    found.append(path.name)
        orchestrator = self.context.orchestrator
        memory = orchestrator.memory_manager
        for name, held in {
            "short_term": memory.short_term._store,
            "vector": memory.vector_store._fallback_documents,
            "context": orchestrator.context_manager._session_registry,
            "pending": orchestrator.pending_questions._items,
            "events": self.context.task_events._users,
            "traces": [list(e) for e in get_tracer().store._events.values()],
            "blobs": get_tracer().store._blob_cache,
        }.items():
            text = repr(held) if name != "events" else repr([list(b.events) for b in held.values()])
            if word.lower() in text.lower():
                found.append(name)
        return found


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    root = tmp_path_factory.mktemp("chatdel")
    config = isolated_config(root)
    config.admin.history_dir = str(root / "admin")
    config.memory.vector_store.enabled = False
    config.memory.knowledge_graph.enabled = False
    config.memory.curation.enabled = False  # rules only: no model call
    with TestClient(create_application(config)) as client:
        memory: Any = client.app.state.context.orchestrator.memory_manager  # type: ignore[attr-defined]
        memory.vector_store = VectorStore("unused", "unused", "unused")  # not connected: keeps its documents in memory
        yield World(client, root)


def test_nothing_of_a_deleted_chat_is_left_and_other_chats_are_whole(world: World) -> None:
    alice, bob = world.uid(world.alice), world.uid(world.bob)
    world.run(world.fill(alice, "s-gone", "Zanzibar"))
    world.run(world.fill(alice, "s-kept", "Timbuktu"))
    world.run(world.fill(bob, "s-bob", "Kathmandu"))
    kept, bobs = world.places_with("Timbuktu"), world.places_with("Kathmandu")
    assert len(world.places_with("Zanzibar")) > 20  # the check itself works

    assert world.client.delete("/api/v1/chat/sessions/s-gone", headers=world.alice).status_code == 204

    assert world.places_with("Zanzibar") == []
    assert world.places_with("Timbuktu") == kept and world.places_with("Kathmandu") == bobs
    assert world.client.get("/api/v1/chat/sessions/s-gone", headers=world.alice).status_code == 404
    assert world.client.delete("/api/v1/chat/sessions/s-gone", headers=world.alice).status_code == 404


def test_someone_elses_chat_is_not_found_and_not_touched(world: World) -> None:
    alice = world.uid(world.alice)
    world.run(world.fill(alice, "s-mine", "Ouagadougou"))
    before = world.places_with("Ouagadougou")
    assert world.client.delete("/api/v1/chat/sessions/s-mine", headers=world.bob).status_code == 404
    assert world.places_with("Ouagadougou") == before


async def _row(world: World, session_id: str) -> DeletedSessionModel:
    async with world.context.database.sessionmaker() as db:
        row = await db.get(DeletedSessionModel, session_id)
        assert row is not None
        return row


async def _age(world: World, session_id: str) -> None:
    """As if the chat had been deleted longer ago than the settling time."""
    async with world.context.database.sessionmaker.begin() as db:
        row = await db.get(DeletedSessionModel, session_id)
        row.deleted_at = datetime.now(UTC) - SETTLE - timedelta(seconds=1)
        row.next_attempt_at = datetime.now(UTC)


def test_late_writes_are_refused_or_purged_and_then_the_purge_ends(world: World) -> None:
    alice = world.uid(world.alice)
    world.run(world.fill(alice, "s-late", "Reykjavik"))
    world.client.delete("/api/v1/chat/sessions/s-late", headers=world.alice)

    async def late() -> None:  # a request that was still running writes its last things
        async with world.context.database.sessionmaker.begin() as db:
            db.add(PlanModel(id="p-late2", goal_id="r-late2", user_id=alice, session_id="s-late", status="x",
                             goal="Reykjavik", tasks=[]))  # fmt: skip
        world.context.admin.history.append_dag({"request_id": "r-late2", "user_id": alice, "goal": "Reykjavik"})
        world._trace("r-s-late", user_id=alice, goal="Reykjavik")
        await world.context.orchestrator.memory_manager.store_interaction(
            "My name is Reykjavik.", {"status": "completed", "results": []}, user_id=alice, session_id="s-late"
        )

    world.run(late())
    assert set(world.places_with("Reykjavik")) == {"plans", next((world.root / "admin").glob("dags-*")).relative_to(world.root).as_posix()}  # fmt: skip
    assert world.run(_row(world, "s-late")).next_attempt_at is not None

    world.run(_age(world, "s-late"))
    assert world.run(world.context.chat_deletion.run_due()) == 1
    assert world.places_with("Reykjavik") == []
    assert world.run(_row(world, "s-late")).next_attempt_at is None


def test_a_place_that_fails_is_tried_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    alice = world.uid(world.alice)
    world.run(world.fill(alice, "s-retry", "Montevideo"))
    history = world.context.admin.history

    def broken(*args: Any) -> int:
        raise OSError("disk")

    with monkeypatch.context() as patch:
        patch.setattr(history, "forget", broken)
        assert world.client.delete("/api/v1/chat/sessions/s-retry", headers=world.alice).status_code == 204
    left = world.places_with("Montevideo")
    assert left and all(place.startswith("admin/") for place in left)
    world.run(_age(world, "s-retry"))
    world.run(world.context.chat_deletion.run_due())
    assert world.places_with("Montevideo") == []


def test_a_message_to_a_deleted_chat_starts_a_new_one(world: World) -> None:
    device = add_device(world.client, world.alice)
    headers = {**world.alice, "X-PAI-Device-Id": device}
    body = {"message": "/help", "device_id": device, "session_id": "s-reuse"}
    first = world.client.post("/api/v1/chat", json=body, headers=headers).json()
    assert first["session_id"] == "s-reuse"
    world.client.delete("/api/v1/chat/sessions/s-reuse", headers=world.alice)

    again = world.client.post("/api/v1/chat", json=body, headers=headers).json()
    assert again["session_id"] != "s-reuse"
    ids = [s["id"] for s in world.client.get("/api/v1/chat/sessions", headers=world.alice).json()]
    assert again["session_id"] in ids and "s-reuse" not in ids


def test_the_audit_log_is_kept(world: World) -> None:
    async def add() -> None:
        async with world.context.database.sessionmaker.begin() as db:
            db.add(AuditEventModel(id="e1", at=NOW, type="t", category="c", outcome="o", request_id="r-s-audit"))

    world.run(world.fill(world.uid(world.alice), "s-audit", "Vladivostok"))
    world.run(add())
    world.client.delete("/api/v1/chat/sessions/s-audit", headers=world.alice)

    async def kept() -> bool:
        async with world.context.database.sessionmaker() as db:
            return await db.get(AuditEventModel, "e1") is not None

    assert world.run(kept())
