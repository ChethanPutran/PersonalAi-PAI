"""document.list on the REAL app: what a user uploads over HTTP is what the capability lists (and nobody else's)."""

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
async def test_listed_documents_match_the_uploads_api(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("docapp")))
    with TestClient(app) as client:
        app.state.context.orchestrator.documents.uploads._dir = tmp_path_factory.mktemp(
            "uploaded"
        )  # not the repo's data/
        alice, bob = signup(client, "alice2@example.com"), signup(client, "bob2@example.com")
        for h, name in ((alice, "notes.txt"), (alice, "budget.csv"), (bob, "bobs.txt")):
            r = client.post(f"/api/v1/documents/uploads?filename={name}", content=b"a,b\n1,2\n", headers=h)
            assert r.status_code == 200, r.text
        rest = client.get("/api/v1/documents/uploads", headers=alice).json()["files"]
        handler = app.state.context.orchestrator.capability_router.builtin_registry.get("document.list").handler
        listed = await handler({}, user_id=_uid(alice))
        assert {d["id"] for d in listed["documents"]} == {f["id"] for f in rest} and listed["total"] == 2
        assert "bobs.txt" not in str(listed)


def test_download_is_owner_only_and_never_rendered(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("dl")))
    with TestClient(app) as client:
        app.state.context.orchestrator.documents.uploads._dir = tmp_path_factory.mktemp("uploaded2")
        alice, bob = signup(client, "alice3@example.com"), signup(client, "bob3@example.com")
        doc = client.post(
            "/api/v1/documents/uploads?filename=l%C3%B6g.csv", content=b"a,b\n1,2\n", headers=alice
        ).json()
        r = client.get(f"/api/v1/documents/uploads/{doc['id']}/download", headers=alice)
        assert r.status_code == 200 and r.content == b"a,b\n1,2\n"
        assert (
            r.headers["content-disposition"].startswith("attachment;")
            and r.headers["x-content-type-options"] == "nosniff"
        )
        assert client.get(f"/api/v1/documents/uploads/{doc['id']}/download", headers=bob).status_code == 404
        assert client.get(f"/api/v1/documents/uploads/{doc['id']}/download").status_code in (401, 403)
