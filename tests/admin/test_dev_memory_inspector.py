"""Memory inspector routes (PAI-MEM-010): dev-only gate, admin only, read-only layer and recall views."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application
from tests.server.test_account_and_remote_access_api import signup

MEM = "/api/v1/system/dev/memory"


def _app(tmp_path_factory, *, dev_tools=True, environment="development"):
    cfg = isolated_config(tmp_path_factory.mktemp("mem"))
    cfg.admin.dev_tools = dev_tools
    cfg.admin.history_dir = str(cfg.logging.log_dir.parent / "admin_history")
    cfg.app.environment = environment
    return create_application(cfg)


@pytest.mark.parametrize("dev_tools,environment", [(False, "development"), (True, "production"), (False, "production")])
def test_every_route_is_404_unless_dev_switch_and_development(tmp_path_factory, dev_tools, environment):
    with TestClient(_app(tmp_path_factory, dev_tools=dev_tools, environment=environment)) as client:
        admin = signup(client, "a@example.com")
        for path in (
            "/users",
            "/overview?user_id=x",
            "/layers/episodic?user_id=x",
            "/quarantine?user_id=x",
            "/recalls",
            "/recalls/abc",
        ):
            assert client.get(MEM + path, headers=admin).status_code == 404, path
        assert client.delete(f"{MEM}/recalls", headers=admin).status_code == 404


@pytest.fixture()
def world(tmp_path_factory):
    app = _app(tmp_path_factory)
    with TestClient(app) as client:
        admin = signup(client, "admin-mem@example.com")  # the first account is the admin
        other = signup(client, "user-mem@example.com")
        yield app, client, admin, other


def _uid(client, admin, email):
    return next(u["id"] for u in client.get(f"{MEM}/users", headers=admin).json()["users"] if u["email"] == email)


def test_a_non_admin_is_refused(world):
    _, client, _, other = world
    assert client.get(f"{MEM}/users", headers=other).status_code in (401, 403)
    assert client.get(f"{MEM}/recalls", headers=other).status_code in (401, 403)


def test_users_layers_and_recalls_end_to_end(world):
    app, client, admin, _ = world
    uid = _uid(client, admin, "user-mem@example.com")
    mm = app.state.context.orchestrator.memory_manager

    import asyncio

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(
            mm.store_interaction(
                "My name is Alice. Take a photo please.",
                {
                    "status": "completed",
                    "results": [{"capability": "chat.reply", "status": "completed", "reply": "Done, photo saved."}],
                },
                user_id=uid,
                session_id="s1",
                request_id="r1",
                success=True,
            )
        )
        loop.run_until_complete(mm.recall_for_prompt("take a photo", user_id=uid, session_id="other", limit=5))
    finally:
        loop.close()

    ov = client.get(f"{MEM}/overview", params={"user_id": uid}, headers=admin).json()
    assert {layer["layer"] for layer in ov["layers"]} == {
        "short_term",
        "episodic",
        "semantic",
        "long_term",
        "procedural",
        "knowledge_graph",
    }
    assert ov["recall_log_size"] == 1

    epi = client.get(f"{MEM}/layers/episodic", params={"user_id": uid}, headers=admin).json()
    assert epi["total"] == 1 and "photo" in epi["items"][0]["text"]
    assert client.get(f"{MEM}/layers/nonsense", params={"user_id": uid}, headers=admin).status_code == 422
    assert client.get(f"{MEM}/layers/episodic", headers=admin).status_code == 422  # a user is required

    rows = client.get(f"{MEM}/recalls", params={"user_id": uid}, headers=admin).json()["recalls"]
    assert len(rows) == 1 and rows[0]["has_prompt_block"] and rows[0]["query"] == "take a photo"
    detail = client.get(f"{MEM}/recalls/{rows[0]['id']}", headers=admin).json()
    assert detail["user_id"] == uid and detail["prompt_block"].startswith("NOTE:")
    assert client.get(f"{MEM}/recalls/missing", headers=admin).status_code == 404

    assert client.get(f"{MEM}/quarantine", params={"user_id": uid}, headers=admin).json() == {"quarantined": []}
    assert client.delete(f"{MEM}/recalls", headers=admin).json() == {"cleared": 1}
    assert client.get(f"{MEM}/recalls", headers=admin).json() == {"recalls": []}
