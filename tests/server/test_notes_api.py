"""GET /notes on the REAL app: a user reads their own notes (written by the notes capabilities) and nobody else's."""
import base64
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402

from pai.server.factory import create_application  # noqa: E402
from tests.server.test_account_and_remote_access_api import signup  # noqa: E402


def _uid(headers):
    payload = headers["Authorization"].split()[1].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


@pytest.mark.asyncio
async def test_notes_list_get_filter_and_isolation(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("notesapp")))
    with TestClient(app) as client:
        alice, bob = signup(client, "alice-n@example.com"), signup(client, "bob-n@example.com")
        store = app.state.context.notes
        a1 = await store.create(_uid(alice), "Groceries", "milk and eggs", ["home"])
        await store.create(_uid(alice), "Paper idea", "try a graph model", ["work"])
        await store.create(_uid(bob), "Bob secret", "private", [])

        r = client.get("/api/v1/notes", headers=alice).json()
        assert r["count"] == 2 and "Bob secret" not in str(r)
        assert r["notes"][0]["title"] == "Paper idea" and r["notes"][0]["body"] == "try a graph model"   # newest first, full text
        assert [n["title"] for n in client.get("/api/v1/notes?tag=home", headers=alice).json()["notes"]] == ["Groceries"]
        assert [n["title"] for n in client.get("/api/v1/notes?query=graph", headers=alice).json()["notes"]] == ["Paper idea"]

        assert client.get(f"/api/v1/notes/{a1['id']}", headers=alice).json()["title"] == "Groceries"
        assert client.get(f"/api/v1/notes/{a1['id']}", headers=bob).status_code == 404
        assert client.get("/api/v1/notes/nope", headers=alice).status_code == 404
        assert client.get("/api/v1/notes?limit=0", headers=alice).status_code == 422
        assert client.get("/api/v1/notes").status_code in (401, 403)
