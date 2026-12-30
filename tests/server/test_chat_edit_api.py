"""Editing a sent message on the REAL app (ISS-0507): it and everything after it leave the chat, which goes on in place."""

from __future__ import annotations

import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.orchestration import chat_edit
from pai.server.factory import create_application
from pai.storage.models import SessionSummaryModel
from pai.storage.repositories.chat import ChatRepository
from tests.server.test_account_and_remote_access_api import add_device, signup

API = "/api/v1"


class Chat:
    """The app with two users. ``/help`` is what the messages say: it is answered without a model."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.context: Any = client.app.state.context  # type: ignore[attr-defined]
        self.alice, self.bob = signup(client, "alice-e@example.com"), signup(client, "bob-e@example.com")
        self.devices = {"alice": add_device(client, self.alice), "bob": add_device(client, self.bob)}

    def run(self, coro: Any) -> Any:
        async def call() -> Any:
            return await coro

        assert self.client.portal is not None
        return self.client.portal.call(call)

    def send(self, text: str, session: str, *, who: str = "alice", status: int = 200, **more: Any) -> str:
        """Send a message; returns the id the client gave it."""
        body = {
            "device_id": self.devices[who],
            "message": text,
            "session_id": session,
            "message_id": uuid.uuid4().hex,
            **more,
        }
        r = self.client.post(f"{API}/chat", json=body, headers=getattr(self, who))
        assert r.status_code == status, r.text
        self.detail = r.json().get("detail")
        return str(body["message_id"])

    def view(self, session: str) -> Any:
        r = self.client.get(f"{API}/chat/sessions/{session}", headers=self.alice)
        assert r.status_code == 200, r.text
        return r.json()

    def texts(self, session: str) -> list[str]:
        """The user's messages; checks that each has exactly one reply after it."""
        messages = self.view(session)["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"] * (len(messages) // 2)
        return [m["content"] for m in messages[::2]]


@pytest.fixture(scope="module")
def chat(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Chat]:
    app = create_application(isolated_config(tmp_path_factory.mktemp("edit")))
    with TestClient(app) as client:
        yield Chat(client)


def test_an_edited_message_replaces_itself_and_everything_after_it_in_the_same_chat(chat: Chat) -> None:
    ids = [chat.send(text, "s1") for text in ("/help one", "/help two", "/help three")]
    chat.send("/help TWO", "s1", edit_message_id=ids[1])
    assert chat.texts("s1") == ["/help one", "/help TWO"]
    assert chat.view("s1")["session"]["message_count"] == 4
    chats = chat.client.get(f"{API}/chat/sessions", headers=chat.alice).json()
    assert [c["id"] for c in chats].count("s1") == 1 and len(chats) == 1, "no second chat appears"


def test_an_edited_message_can_be_edited_again(chat: Chat) -> None:
    first = chat.send("/help a", "s2")
    second = chat.send("/help b", "s2", edit_message_id=first)
    chat.send("/help c", "s2", edit_message_id=second)
    assert chat.texts("s2") == ["/help c"]


def test_the_title_follows_the_first_message_unless_the_user_chose_one(chat: Chat) -> None:
    first = chat.send("/help old", "s3")
    second = chat.send("/help new", "s3", edit_message_id=first)
    assert chat.view("s3")["session"]["title"] == "/help new"
    chat.client.patch(f"{API}/chat/sessions/s3", json={"title": "Mine"}, headers=chat.alice)
    chat.send("/help newer", "s3", edit_message_id=second)
    assert chat.view("s3")["session"]["title"] == "Mine"


def test_only_ones_own_message_of_that_chat_can_be_edited(chat: Chat) -> None:
    mine, other = chat.send("/help x", "s4"), chat.send("/help y", "s5")
    reply = chat.view("s4")["messages"][1]["id"]
    for target, session, who in (
        (mine, "s4", "bob"),
        (other, "s4", "alice"),
        (reply, "s4", "alice"),
        ("nothing", "s4", "alice"),
    ):
        chat.send("/help stolen", session, who=who, status=404, edit_message_id=target)
    assert chat.texts("s4") == ["/help x"] and chat.texts("s5") == ["/help y"]


def test_sending_the_same_message_again_neither_stores_it_twice_nor_removes_more(chat: Chat) -> None:
    first = chat.send("/help 1", "s6")
    again = uuid.uuid4().hex
    chat.send("/help 2", "s6", edit_message_id=first, message_id=again)
    chat.send("/help 2", "s6", edit_message_id=first, message_id=again)  # the client did not get the answer
    assert [m["content"] for m in chat.view("s6")["messages"] if m["role"] == "user"] == ["/help 2"]
    chat.send("/help 2", "s7", status=409, message_id=again)
    chat.send("/help 2", "s6", who="bob", status=409, message_id=again)


def test_a_chat_that_is_still_working_is_not_edited(chat: Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    first = chat.send("/help 1", "s8")
    monkeypatch.setattr(chat_edit, "_is_running", lambda *_: True)
    monkeypatch.setattr(chat_edit.wait_until_idle, "__kwdefaults__", {"within": 0.2})
    chat.send("/help 2", "s8", status=409, edit_message_id=first)
    assert "Stop it" in chat.detail and chat.texts("s8") == ["/help 1"]


def test_nothing_kept_about_the_removed_turns_reaches_the_next_answer(chat: Chat) -> None:
    orchestrator, uid = chat.context.orchestrator, chat.client.get(f"{API}/auth/me", headers=chat.alice).json()["id"]
    chat.send("/help kept", "s9")
    second = chat.send("/help PELICAN", "s9")
    memory = orchestrator.memory_manager

    async def remember() -> None:
        async with chat.context.database.session() as db:
            repo = ChatRepository(db)
            await repo.append_message("s9", "user", "PELICAN", metadata={"request_id": "r-gone"})
            db.add(SessionSummaryModel(session_id="s9", user_id=uid, text="PELICAN", covered_count=4))
        for request, word in (("r-kept", "HERON"), ("r-gone", "PELICAN")):
            result = {"status": "completed", "results": [{"capability": "notes.list", "status": "completed"}]}
            await memory.store_interaction(
                f"find the {word} notes", result, user_id=uid, session_id="s9", request_id=request
            )
        orchestrator.pending_questions.remember(uid, "s9", "PELICAN", "Which one?")

    async def held() -> str:
        async with chat.context.database.session() as db:
            summary = await db.get(SessionSummaryModel, "s9")
        return repr(
            (
                summary and summary.text,
                [r for r in memory.short_term._store if r.session_id == "s9"],
                await memory.episodic.for_session(uid, "s9"),
                [d for d in memory.vector_store._fallback_documents if "s9" in repr(d)],
                orchestrator.pending_questions._items,
            )
        )

    chat.run(remember())
    assert "PELICAN" in chat.run(held())
    chat.send("/help changed", "s9", edit_message_id=second)
    left = chat.run(held())
    assert "PELICAN" not in left and "HERON" in left


def test_the_stream_route_edits_too(chat: Chat) -> None:
    first = chat.send("/help 1", "s10")
    body = {"device_id": chat.devices["alice"], "message": "/help 2", "session_id": "s10", "edit_message_id": first}
    r = chat.client.post(f"{API}/chat/stream", json=body, headers=chat.alice)
    assert "event: done" in r.text and chat.texts("s10") == ["/help 2"]
    r = chat.client.post(f"{API}/chat/stream", json=body, headers=chat.alice)
    assert "event: error" in r.text and "no longer in this chat" in r.text and chat.texts("s10") == ["/help 2"]
