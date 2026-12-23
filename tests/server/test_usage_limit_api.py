"""HTTP level, on the real app: the admin sets an account's monthly LLM limit, the account sees its own usage,
a user over the limit gets a plain message (no model call), and slash commands still answer."""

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
    app = create_application(isolated_config(tmp_path_factory.mktemp("usage")))
    with TestClient(app) as client:
        admin, bob = (
            signup(client, "admin@example.com"),
            signup(client, "bob@example.com"),
        )  # the first account is the admin
        bob_id = client.get(f"{API}/account/profile", headers=bob).json()["id"]
        tracker = app.state.context.orchestrator.usage_guard._tracker
        yield client, admin, bob, bob_id, tracker


def put_limit(client, headers, uid, value):
    return client.put(f"{API}/system/users/{uid}/usage-limit", json={"limit_usd": value}, headers=headers)


def test_only_an_admin_can_set_or_list_limits(world):
    client, admin, bob, bob_id, _ = world
    assert put_limit(client, bob, bob_id, 100).status_code == 403  # not even your own
    assert client.get(f"{API}/system/users/usage", headers=bob).status_code == 403
    assert client.get(f"{API}/system/users/usage", headers=admin).status_code == 200


def test_bad_values_and_unknown_accounts_are_rejected(world):
    client, admin, _, bob_id, _ = world
    assert put_limit(client, admin, bob_id, -1).status_code == 422
    assert put_limit(client, admin, bob_id, 10_000_000).status_code == 422
    assert put_limit(client, admin, "no-such-user", 5).status_code == 404


def test_the_account_sees_its_own_usage_and_limit(world):
    client, admin, bob, bob_id, tracker = world
    first = client.get(f"{API}/account/usage", headers=bob).json()
    assert first["unlimited"] is True and first["used_usd"] == 0
    tracker.record(
        provider="p",
        model="m",
        prompt_tokens=1,
        completion_tokens=1,
        total_tokens=2,
        cost_usd=0.5,
        cost_source="configured",
        user_id=bob_id,
    )
    r = put_limit(client, admin, bob_id, 2.0)
    assert r.status_code == 200 and r.json()["limit_usd"] == 2.0 and r.json()["limit_source"] == "account"
    mine = client.get(f"{API}/account/usage", headers=bob).json()
    assert mine["used_usd"] == 0.5 and mine["limit_usd"] == 2.0 and mine["percent"] == 25.0 and not mine["exceeded"]
    admin_view = client.get(f"{API}/account/usage", headers=admin).json()
    assert admin_view["used_usd"] == 0  # per account, not the server total
    listed = {u["email"]: u for u in client.get(f"{API}/system/users/usage", headers=admin).json()["users"]}
    assert listed["bob@example.com"]["used_usd"] == 0.5


def test_over_the_limit_chat_fails_plainly_and_slash_commands_still_work(world):
    client, admin, bob, bob_id, tracker = world
    assert put_limit(client, admin, bob_id, 2.0).status_code == 200  # its own limit: the test also runs alone
    tracker.record(
        provider="p",
        model="m",
        prompt_tokens=1,
        completion_tokens=1,
        total_tokens=2,
        cost_usd=5.0,
        cost_source="configured",
        user_id=bob_id,
    )
    assert client.get(f"{API}/account/usage", headers=bob).json()["exceeded"] is True
    reg = client.post(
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
        headers=bob,
    )
    web = reg.json()["device_id"]
    r = client.post(f"{API}/chat", json={"device_id": web, "message": "tell me a joke"}, headers=bob)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "failed" and "reached your usage limit" in body["message"]
    cmd = client.post(f"{API}/chat", json={"device_id": web, "message": "/usage"}, headers=bob).json()
    assert cmd["status"] != "failed" and "reached your usage limit" not in cmd["message"], cmd


def test_raising_or_clearing_the_limit_takes_effect_at_once(world):
    client, admin, bob, bob_id, _ = world
    assert put_limit(client, admin, bob_id, 1000).status_code == 200
    assert client.get(f"{API}/account/usage", headers=bob).json()["exceeded"] is False
    cleared = put_limit(client, admin, bob_id, None).json()
    assert cleared["unlimited"] is True and cleared["limit_source"] == "none"
