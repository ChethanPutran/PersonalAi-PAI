"""Saved prompts on the real app: owner only, validated, capped, and nothing is ever executed by the route."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from pai.models.saved_prompt import MAX_SAVED_PROMPT_CHARS, MAX_SAVED_PROMPTS_PER_USER
from pai.server.factory import create_application

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

API = "/api/v1"


def _reg(client: TestClient, email: str) -> dict[str, str]:
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_save_list_use_delete_and_ownership(tmp_path: Path) -> None:
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:
        alice, bob = _reg(client, "alice@example.com"), _reg(client, "bob@example.com")
        url = f"{API}/saved-prompts"
        assert client.get(url, headers=alice).json() == {"prompts": [], "count": 0}

        first = client.post(url, json={"text": "  Summarize my inbox.\nBe brief.  "}, headers=alice)
        assert first.status_code == 201
        body = first.json()
        assert body["text"] == "Summarize my inbox.\nBe brief." and body["title"] == "Summarize my inbox."
        assert body["last_used_at"] is None
        second = client.post(url, json={"text": "Check disk space.", "title": "Disk"}, headers=alice).json()
        assert second["title"] == "Disk"

        listed = client.get(url, headers=alice).json()
        assert [p["title"] for p in listed["prompts"]] == ["Disk", "Summarize my inbox."], "newest first"
        used = client.post(f"{url}/{body['id']}/used", headers=alice).json()
        assert used["last_used_at"] is not None
        top = client.get(url, headers=alice).json()["prompts"][0]
        assert top["id"] == body["id"], "used moves up"

        # someone else's prompt reads as not found, for every verb; and their list is their own
        assert client.get(url, headers=bob).json()["count"] == 0
        assert client.post(f"{url}/{body['id']}/used", headers=bob).status_code == 404
        assert client.delete(f"{url}/{body['id']}", headers=bob).status_code == 404
        assert client.get(url, headers=alice).json()["count"] == 2

        assert client.delete(f"{url}/{body['id']}", headers=alice).status_code == 204
        assert client.delete(f"{url}/{body['id']}", headers=alice).status_code == 404
        assert client.get(url).status_code in (401, 403)


def test_blank_and_oversized_text_are_refused(tmp_path: Path) -> None:
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:
        headers = _reg(client, "carol@example.com")
        url = f"{API}/saved-prompts"
        assert client.post(url, json={"text": "   "}, headers=headers).status_code == 422
        assert client.post(url, json={"text": ""}, headers=headers).status_code == 422
        assert client.post(url, json={"text": "x" * (MAX_SAVED_PROMPT_CHARS + 1)}, headers=headers).status_code == 422
        assert client.post(url, json={"text": "ok", "title": "t" * 500}, headers=headers).status_code == 422
        assert client.get(url, headers=headers).json()["count"] == 0


def test_a_user_can_keep_only_so_many(tmp_path: Path) -> None:
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:
        headers = _reg(client, "dave@example.com")
        other = _reg(client, "erin@example.com")
        url = f"{API}/saved-prompts"
        for i in range(MAX_SAVED_PROMPTS_PER_USER):
            assert client.post(url, json={"text": f"request {i}"}, headers=headers).status_code == 201
        over = client.post(url, json={"text": "one too many"}, headers=headers)
        assert over.status_code == 409 and over.json()["detail"]["code"] == "saved_prompt_limit"
        assert client.post(url, json={"text": "mine"}, headers=other).status_code == 201, "the cap is per user"
