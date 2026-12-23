"""Built-in plugins (agent, web_search, maps, notes, documents) are switched per USER: enabling from any device (or the
web) turns them on for all the user's devices, the per-device remote switches do not apply, and they cannot be installed."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application
from tests.server.test_account_and_remote_access_api import add_device, signup

BUILTINS = ("agent", "web_search", "maps", "notes", "todo", "documents")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("builtin")))
    with TestClient(app) as client:
        h = signup(client, "bob@example.com")
        yield client, h, add_device(client, h), add_device(client, h), app


def _account_plugins(client, h):
    r = client.get("/api/v1/account/plugins", headers=h)
    assert r.status_code == 200, r.text
    return {p["id"]: p for p in r.json()["plugins"]}


def test_builtins_are_listed_per_user_and_off_by_default(world):
    client, h, *_ = world
    by_id = _account_plugins(client, h)
    for pid in BUILTINS:
        assert by_id[pid]["builtin"] is True and by_id[pid]["enabled"] is False


@pytest.mark.parametrize("pid", BUILTINS)
def test_enable_from_one_device_applies_to_every_device(world, pid):
    client, h, dev_a, dev_b, _app = world
    # dev_a is the *target* but the request comes from nowhere in particular: the remote switches are off (default),
    # which would be a 403 for a real device plugin. For a built-in it must just work.
    r = client.post(f"/api/v1/plugins/{pid}/enable", json={"device_id": dev_a}, headers={**h, "X-PAI-Device-Id": dev_b})
    assert r.status_code == 200, r.text
    assert _account_plugins(client, h)[pid]["enabled"]  # user-level: same for every device
    r = client.post(f"/api/v1/plugins/{pid}/disable", json={"device_id": dev_b}, headers=h)
    assert r.status_code == 200, r.text
    assert not _account_plugins(client, h)[pid]["enabled"]


def test_a_builtin_cannot_be_installed_on_a_device(world):
    client, h, dev_a, *_ = world
    r = client.post("/api/v1/plugins/notes/install", json={"device_id": dev_a}, headers=h)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "builtin_plugin"


def test_enable_and_disable_are_audited(world):
    client, h, _dev_a, _dev_b, app = world
    seen = []
    app.state.context.orchestrator.security_manager.audit_logger.add_listener(seen.append)
    assert client.post("/api/v1/plugins/notes/enable", json={}, headers=h).status_code == 200
    assert client.post("/api/v1/plugins/notes/disable", json={}, headers=h).status_code == 200
    kinds = [(e.event_type.value, e.plugin_id) for e in seen]
    assert ("plugin_enabled", "notes") in kinds and ("plugin_disabled", "notes") in kinds
