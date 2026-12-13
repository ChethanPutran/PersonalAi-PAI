"""HTTP level, on the real app: the /servers routes, ownership, the device-delete hook and device-token refusal."""

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
sys.path.insert(0, str(Path(__file__).parent))
from helpers import isolated_config
from ms_fakes import Devices, FakeProvider

from pai.config.models.managed_servers import ManagedServersConfig
from pai.devices.enrollment import mint_enrollment
from pai.managed_servers import ManagedServerService
from pai.server.factory import create_application

API = "/api/v1"
DEVICE = {
    "name": "Laptop",
    "device_type": "desktop",
    "app_version": "1.0.0",
    "runtime_version": "1.0.0",
    "platform": "linux",
    "platform_version": "6",
    "os_version": "6.1",
    "architecture": "x86_64",
}


def signup(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return r.json()["user_id"], {"Authorization": "Bearer " + r.json()["access_token"]}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("srv")))
    with TestClient(app) as client:
        admin = signup(client, "admin@example.com")  # the first account becomes the admin
        alice = signup(client, "alice-srv@example.com")
        mallory = signup(client, "mallory-srv@example.com")
        yield app, client, admin, alice, mallory


def enable(world):
    app, _client, *_ = world
    ctx = app.state.context
    ref = {}
    svc = ManagedServerService(
        config=ManagedServersConfig(enabled=True, start_timeout_seconds=10),
        provider=FakeProvider(ref),
        devices=Devices(ctx.orchestrator.device_manager),
        session_factory=ctx.database.sessionmaker,
        poll_seconds=0.01,
    )
    ref["svc"] = svc
    original = ctx.managed_servers
    ctx.managed_servers = svc
    return svc, original


@pytest.fixture()
def on(world):
    svc, original = enable(world)
    yield svc
    world[0].state.context.managed_servers = original


def wait_for(client, headers, status, tries=100):
    for _ in range(tries):
        s = client.get(f"{API}/servers/me", headers=headers).json()["server"]
        if s and s["status"] == status:
            return s
        time.sleep(0.05)
    raise AssertionError(f"never reached {status}: {s}")


def gone(client, headers, tries=100):
    for _ in range(tries):
        if client.get(f"{API}/servers/me", headers=headers).json()["server"] is None:
            return
        time.sleep(0.05)
    raise AssertionError("server was not removed")


def test_feature_is_off_by_default(world):
    _, client, _, (_, alice), _ = world
    assert client.get(f"{API}/servers/options", headers=alice).json() == {"enabled": False}
    assert client.get(f"{API}/servers/me", headers=alice).json() == {"enabled": False, "server": None}
    r = client.post(f"{API}/servers", json={"name": "x"}, headers=alice)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "managed_servers_disabled"


def test_routes_need_a_login(world):
    _, client, *_ = world
    assert client.get(f"{API}/servers/me").status_code == 401
    assert client.post(f"{API}/servers", json={"name": "x"}).status_code == 401


def test_options_describe_the_form(world, on):
    _, client, _, (_, alice), _ = world
    o = client.get(f"{API}/servers/options", headers=alice).json()
    assert o["enabled"] and o["default_preset"] == "medium" and set(o["presets"]) == {"small", "medium", "large"}
    assert o["idle_timeout"] == {"default": 30, "min": 5, "max": 1440}
    assert o["defaults"]["allow_terminal"] is False


def test_create_stop_start_update_logs_and_remove(world, on):
    _, client, _, (_alice_id, alice), _ = world
    r = client.post(
        f"{API}/servers",
        headers=alice,
        json={
            "name": "Heavy jobs",
            "preset": "large",
            "idle_timeout_minutes": 45,
            "allow_remote_install": True,
            "allow_remote_invoke": True,
            "allow_terminal": True,
            "allow_log_streaming": False,
        },
    )
    assert r.status_code == 202, r.text
    assert r.json()["server"]["status"] == "creating"
    s = wait_for(client, alice, "running")
    assert s["preset"] == "large" and s["idle_timeout_minutes"] == 45 and s["resources"]["cpus"] == 4
    # the switches picked at creation are the device's own switches
    ra = client.get(f"{API}/devices/{s['device_id']}/remote-access", headers=alice).json()
    assert ra["allow_remote_install"] and ra["allow_remote_invoke"]
    assert client.get(f"{API}/devices/{s['device_id']}/terminal-access", headers=alice).json()["allow_terminal"] is True

    assert client.get(f"{API}/servers/me/logs", headers=alice).json() == {"logs": "log line"}
    assert (
        client.patch(f"{API}/servers/me", headers=alice, json={"name": "Renamed", "idle_timeout_minutes": 60}).json()[
            "server"
        ]["name"]
        == "Renamed"
    )
    assert client.patch(f"{API}/servers/me", headers=alice, json={"idle_timeout_minutes": 2}).status_code == 400

    assert client.post(f"{API}/servers/me/stop", headers=alice).status_code == 202
    wait_for(client, alice, "stopped")
    assert client.post(f"{API}/servers/me/start", headers=alice).status_code == 202
    wait_for(client, alice, "running")

    assert client.delete(f"{API}/servers/me", headers=alice).status_code == 202
    gone(client, alice)
    assert client.get(f"{API}/devices/{s['device_id']}/remote-access", headers=alice).status_code == 404


def test_log_level_is_the_only_agent_setting_a_user_can_send(world, on):
    _, client, _, (_, alice), _ = world
    assert (
        client.post(
            f"{API}/servers", headers=alice, json={"name": "t", "agent_settings": {"reconcile_interval": 5}}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"{API}/servers", headers=alice, json={"name": "t", "agent_settings": {"log_dir": "/x"}}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"{API}/servers", headers=alice, json={"name": "t", "agent_settings": {"log_level": "LOUD"}}
        ).status_code
        == 400
    )
    r = client.post(f"{API}/servers", headers=alice, json={"name": "t", "agent_settings": {"log_level": "debug"}})
    assert r.status_code == 202 and r.json()["server"]["agent_settings"] == {"log_level": "DEBUG"}
    assert client.delete(f"{API}/servers/me", headers=alice).status_code == 202
    gone(client, alice)


def test_one_server_per_user_and_validation_errors_carry_a_code(world, on):
    _, client, _, (_, alice), _ = world
    assert client.post(f"{API}/servers", json={"name": "a"}, headers=alice).status_code == 202
    wait_for(client, alice, "running")
    r = client.post(f"{API}/servers", json={"name": "b"}, headers=alice)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "server_limit_reached"
    client.delete(f"{API}/servers/me", headers=alice)
    gone(client, alice)
    for body, code in (
        ({"name": "a", "preset": "huge"}, "unknown_preset"),
        ({"name": "a", "idle_timeout_minutes": 2}, "invalid_idle_timeout"),
    ):
        r = client.post(f"{API}/servers", json=body, headers=alice)
        assert r.status_code == 400 and r.json()["detail"]["code"] == code
    assert client.post(f"{API}/servers", json={"name": ""}, headers=alice).status_code == 422


def test_users_cannot_see_or_touch_each_others_server(world, on):
    _, client, _, (_, alice), (_, mallory) = world
    client.post(f"{API}/servers", json={"name": "alice's"}, headers=alice)
    wait_for(client, alice, "running")
    assert client.get(f"{API}/servers/me", headers=mallory).json()["server"] is None
    for method, path in (
        ("POST", "/servers/me/stop"),
        ("POST", "/servers/me/start"),
        ("DELETE", "/servers/me"),
        ("GET", "/servers/me/logs"),
    ):
        r = client.request(method, API + path, headers=mallory)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "no_server", (method, path)
    assert client.get(f"{API}/servers/me", headers=alice).json()["server"]["status"] == "running"
    client.delete(f"{API}/servers/me", headers=alice)
    gone(client, alice)


def test_removing_the_servers_device_removes_the_server_but_other_devices_are_untouched(world, on):
    _, client, _, (_, alice), _ = world
    client.post(f"{API}/servers", json={"name": "s"}, headers=alice)
    server = wait_for(client, alice, "running")
    other = client.post(f"{API}/devices/register", json={"device": DEVICE}, headers=alice).json()["device_id"]
    assert client.delete(f"{API}/devices/{other}", headers=alice).status_code == 204
    assert client.get(f"{API}/servers/me", headers=alice).json()["server"]["status"] == "running"
    assert client.delete(f"{API}/devices/{server['device_id']}", headers=alice).status_code == 204
    gone(client, alice)


def test_admin_lists_and_removes_any_server_and_users_cannot(world, on):
    _, client, (_, admin), (_, alice), (_, mallory) = world
    client.post(f"{API}/servers", json={"name": "s"}, headers=alice)
    server = wait_for(client, alice, "running")
    assert client.get(f"{API}/servers/admin/all", headers=mallory).status_code == 403
    assert client.delete(f"{API}/servers/admin/{server['id']}", headers=mallory).status_code == 403
    listed = client.get(f"{API}/servers/admin/all", headers=admin).json()["servers"]
    assert [x["id"] for x in listed] == [server["id"]] and listed[0]["user_id"]
    assert client.delete(f"{API}/servers/admin/nope", headers=admin).status_code == 404
    assert client.delete(f"{API}/servers/admin/{server['id']}", headers=admin).status_code == 202
    gone(client, alice)


def test_the_containers_own_credential_cannot_use_these_routes(world, on):
    app, client, _, (alice_id, alice), _ = world
    client.post(f"{API}/servers", json={"name": "s"}, headers=alice)
    server = wait_for(client, alice, "running")

    async def mint():
        async with app.state.context.database.session() as s:
            return await mint_enrollment(s, alice_id, server["device_id"])

    secret = client.portal.call(mint)
    token = client.post(f"{API}/devices/enroll", json={"enroll_token": secret}).json()["access_token"]
    h = {"Authorization": f"Bearer {token}"}
    for method, path in (
        ("GET", "/servers/me"),
        ("DELETE", "/servers/me"),
        ("POST", "/servers/me/stop"),
        ("POST", "/servers"),
        ("GET", "/servers/admin/all"),
    ):
        r = client.request(method, API + path, headers=h, json={"name": "x"} if method == "POST" else None)
        assert r.status_code == 403 and r.json()["code"] == "device_scope", (method, path)
    client.delete(f"{API}/servers/me", headers=alice)
    gone(client, alice)


def test_admin_stops_a_server_and_sets_its_monthly_hours(world, on):
    _, client, (_, admin), (_, alice), (_, mallory) = world
    client.post(f"{API}/servers", json={"name": "s"}, headers=alice)
    server = wait_for(client, alice, "running")
    sid = server["id"]
    assert server["usage"]["limit_hours"] is None
    for headers in (mallory, alice):
        assert client.post(f"{API}/servers/admin/{sid}/stop", headers=headers).status_code == 403
        assert (
            client.put(f"{API}/servers/admin/{sid}/hours-limit", json={"hours": 5}, headers=headers).status_code == 403
        )
    r = client.put(f"{API}/servers/admin/{sid}/hours-limit", json={"hours": 5}, headers=admin)
    assert r.status_code == 200 and r.json()["server"]["usage"]["limit_hours"] == 5
    assert client.put(f"{API}/servers/admin/{sid}/hours-limit", json={"hours": 0}, headers=admin).status_code == 422
    assert (
        client.put(f"{API}/servers/admin/{sid}/hours-limit", json={"hours": None}, headers=admin).json()["server"][
            "usage"
        ]["limit_hours"]
        is None
    )
    assert client.post(f"{API}/servers/admin/nope/stop", headers=admin).status_code == 404
    assert client.post(f"{API}/servers/admin/{sid}/stop", headers=admin).status_code == 202
    assert wait_for(client, alice, "stopped")["status_reason"] == "admin"
    listing = client.get(f"{API}/servers/admin/all", headers=admin).json()
    assert listing["sandbox"] is None and listing["sandbox_required"] is False
    client.delete(f"{API}/servers/me", headers=alice)
    gone(client, alice)
