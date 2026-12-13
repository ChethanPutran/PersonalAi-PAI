"""GET /chat/search on the real app: finds your own conversations, never anyone else's, validates input."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application

API = "/api/v1"


def signup(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("search")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice@example.com"), signup(client, "bob@example.com")
        # /usage is a slash command: answered without a model, stored in the chat, so it is searchable text
        for who, sid in ((alice, "alice-1"), (bob, "bob-1")):
            web = client.post(
                f"{API}/devices/register",
                json={
                    "device": {
                        "name": "Web",
                        "device_type": "desktop",
                        "app_version": "1.0.0",
                        "runtime_version": "1.0.0",
                        "platform": "linux",
                        "platform_version": "6",
                        "os_version": "6.1",
                        "architecture": "x86_64",
                    }
                },
                headers=who,
            ).json()["device_id"]
            r = client.post(f"{API}/chat", json={"device_id": web, "session_id": sid, "message": "/time"}, headers=who)
            assert r.status_code == 200, r.text
        yield client, alice, bob


def test_finds_your_conversation_by_message_text(world):
    client, alice, _ = world
    hits = client.get(f"{API}/chat/search", params={"q": "/TIME"}, headers=alice).json()
    assert [h["session"]["id"] for h in hits] == ["alice-1"]
    assert hits[0]["matches"] >= 1 and "/time" in hits[0]["snippet"].lower() and hits[0]["role"] == "user"


def test_other_accounts_never_show_up(world):
    client, alice, bob = world
    assert [h["session"]["id"] for h in client.get(f"{API}/chat/search", params={"q": "time"}, headers=bob).json()] == [
        "bob-1"
    ]
    assert client.get(f"{API}/chat/search", params={"q": "zzz-nothing"}, headers=alice).json() == []


def test_needs_a_query_and_a_login(world):
    client, alice, _ = world
    assert client.get(f"{API}/chat/search", headers=alice).status_code == 422
    assert client.get(f"{API}/chat/search", params={"q": "   "}, headers=alice).status_code == 422
    assert client.get(f"{API}/chat/search", params={"q": "x" * 201}, headers=alice).status_code == 422
    assert client.get(f"{API}/chat/search", params={"q": "time"}).status_code == 401


def test_the_chat_page_has_both_search_boxes(world):
    client, _, _ = world
    page = client.get("/chat")
    assert page.status_code == 200
    for marker in ('id="q"', 'id="fq"', "/chat/search?q="):
        assert marker in page.text, marker
