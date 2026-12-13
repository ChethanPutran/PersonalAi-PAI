"""GET /notes on the REAL app: a user reads their own notes (written by the notes capabilities) and nobody else's."""

import base64
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application
from tests.server.test_account_and_remote_access_api import signup


def _uid(headers):
    payload = headers["Authorization"].split()[1].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


@pytest.mark.asyncio
async def test_notes_list_get_filter_and_isolation(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("notesapp")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-n@example.com"), signup(client, "bob-n@example.com")
        for h in (alice, bob):
            assert client.post("/api/v1/plugins/notes/enable", json={}, headers=h).status_code == 200
        store = app.state.context.notes
        a1 = await store.create(_uid(alice), "Groceries", "milk and eggs", ["home"])
        await store.create(_uid(alice), "Paper idea", "try a graph model", ["work"])
        await store.create(_uid(bob), "Bob secret", "private", [])

        r = client.get("/api/v1/notes", headers=alice).json()
        assert r["count"] == 2 and "Bob secret" not in str(r)
        assert (
            r["notes"][0]["title"] == "Paper idea" and r["notes"][0]["body"] == "try a graph model"
        )  # newest first, full text
        assert [n["title"] for n in client.get("/api/v1/notes?tag=home", headers=alice).json()["notes"]] == [
            "Groceries"
        ]
        assert [n["title"] for n in client.get("/api/v1/notes?query=graph", headers=alice).json()["notes"]] == [
            "Paper idea"
        ]

        assert client.get(f"/api/v1/notes/{a1['id']}", headers=alice).json()["title"] == "Groceries"
        assert client.get(f"/api/v1/notes/{a1['id']}", headers=bob).status_code == 404
        assert client.get("/api/v1/notes/nope", headers=alice).status_code == 404
        assert client.get("/api/v1/notes?limit=0", headers=alice).status_code == 422
        assert client.get("/api/v1/notes").status_code in (401, 403)


@pytest.mark.asyncio
async def test_notes_create_edit_rename_delete_and_isolation(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("notesapp-w")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-w@example.com"), signup(client, "bob-w@example.com")
        for h in (alice, bob):
            assert client.post("/api/v1/plugins/notes/enable", json={}, headers=h).status_code == 200
        r = client.post("/api/v1/notes", headers=alice, json={"title": " Plan ", "body": "one", "tags": ["Work"]})
        assert r.status_code == 201
        note = r.json()
        assert note["title"] == "Plan" and note["tags"] == ["work"]
        nid = note["id"]

        assert client.post("/api/v1/notes", headers=alice, json={"title": "  "}).status_code == 422
        assert client.post("/api/v1/notes", json={"title": "x"}).status_code in (401, 403)

        r = client.put(f"/api/v1/notes/{nid}", headers=alice, json={"title": "Plan v2"})
        assert (
            r.status_code == 200 and r.json()["title"] == "Plan v2" and r.json()["body"] == "one"
        )  # only sent fields change
        assert (
            client.put(f"/api/v1/notes/{nid}", headers=alice, json={"body": "two", "tags": []}).json()["body"] == "two"
        )
        assert client.put(f"/api/v1/notes/{nid}", headers=alice, json={}).status_code == 422
        assert client.put(f"/api/v1/notes/{nid}", headers=alice, json={"title": ""}).status_code == 422

        assert client.put(f"/api/v1/notes/{nid}", headers=bob, json={"title": "hax"}).status_code == 404
        assert client.delete(f"/api/v1/notes/{nid}", headers=bob).status_code == 404
        assert client.get(f"/api/v1/notes/{nid}", headers=alice).json()["title"] == "Plan v2"

        assert client.delete(f"/api/v1/notes/{nid}", headers=alice).json() == {"deleted": nid}
        assert client.get(f"/api/v1/notes/{nid}", headers=alice).status_code == 404
        assert client.delete(f"/api/v1/notes/{nid}", headers=alice).status_code == 404


@pytest.mark.asyncio
async def test_notes_routes_refuse_while_the_plugin_is_off(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("notesapp-off")))
    with TestClient(app) as client:
        h = signup(client, "carol-off@example.com")
        calls = [
            client.get("/api/v1/notes", headers=h),
            client.post("/api/v1/notes", headers=h, json={"title": "x"}),
            client.get("/api/v1/notes/abc", headers=h),
            client.put("/api/v1/notes/abc", headers=h, json={"title": "x"}),
            client.delete("/api/v1/notes/abc", headers=h),
        ]
        for r in calls:
            assert r.status_code == 403 and r.json()["detail"]["code"] == "notes_plugin_disabled"
        assert client.post("/api/v1/plugins/notes/enable", json={}, headers=h).status_code == 200
        assert client.get("/api/v1/notes", headers=h).status_code == 200
        assert client.post("/api/v1/plugins/notes/disable", json={}, headers=h).status_code == 200
        assert client.get("/api/v1/notes", headers=h).status_code == 403
