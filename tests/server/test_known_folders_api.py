"""Known-folders report: a device reports about itself, the owner reads it, nobody else can (PAI-PLG-015)."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.devices.enrollment import mint_enrollment
from pai.server.factory import create_application

API = "/api/v1"
DEVICE = {
    "name": "phone",
    "device_type": "mobile",
    "app_version": "1.0.0",
    "runtime_version": "1.0.0",
    "platform": "android",
    "platform_version": "14",
    "os_version": "14",
    "architecture": "arm64",
}


def signup(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return r.json()["user_id"], {"Authorization": "Bearer " + r.json()["access_token"]}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("known_folders")))
    with TestClient(app) as client:
        alice_id, alice = signup(client, "alice@example.com")
        _mallory_id, mallory = signup(client, "mallory@example.com")
        for dev in ("phone-1", "phone-2"):
            assert (
                client.post(
                    f"{API}/devices/register", json={"device": DEVICE, "device_id": dev}, headers=alice
                ).status_code
                == 200
            )
        yield app, client, alice_id, alice, mallory


def device_token(app, client, user_id, device_id):
    async def go():
        async with app.state.context.database.session() as s:
            return await mint_enrollment(s, user_id, device_id)

    secret = client.portal.call(go)
    return {
        "Authorization": "Bearer "
        + client.post(f"{API}/devices/enroll", json={"enroll_token": secret}).json()["access_token"]
    }


REPORT = {
    "folders": {
        "downloads": "/storage/emulated/0/Download",
        "documents": "/storage/emulated/0/Documents",
        "evil": "/etc",
    },
    "volumes": ["/storage/ABCD-1234"],
}


def test_the_owner_can_report_and_read_back_only_the_clean_part(world):
    _app, client, _uid, alice, _ = world
    r = client.post(f"{API}/devices/phone-1/known-folders", json=REPORT, headers=alice)
    assert r.status_code == 200 and r.json()["folders"] == ["documents", "downloads"], r.text
    got = client.get(f"{API}/devices/phone-1/known-folders", headers=alice).json()
    assert got["folders"]["downloads"] == "/storage/emulated/0/Download" and "evil" not in got["folders"]
    assert got["volumes"] == ["/storage/ABCD-1234"] and got["reported_at"]


def test_a_device_credential_may_report_about_itself_only(world):
    app, client, uid, _alice, _ = world
    h = device_token(app, client, uid, "phone-2")
    assert client.post(f"{API}/devices/phone-2/known-folders", json=REPORT, headers=h).status_code == 200
    other = client.post(f"{API}/devices/phone-1/known-folders", json=REPORT, headers=h)
    assert other.status_code == 403 and other.json().get("code") == "device_scope"
    # reading is the owner's: a device credential is not allowed to
    assert client.get(f"{API}/devices/phone-2/known-folders", headers=h).status_code == 403


def test_someone_elses_device_is_not_found_for_report_and_read(world):
    _app, client, _uid, _alice, mallory = world
    assert client.post(f"{API}/devices/phone-1/known-folders", json=REPORT, headers=mallory).status_code == 404
    assert client.get(f"{API}/devices/phone-1/known-folders", headers=mallory).status_code == 404


def test_a_device_that_never_reported_reads_as_empty(world):
    app, client, uid, alice, _ = world
    assert (
        client.post(
            f"{API}/devices/register", json={"device": DEVICE, "device_id": "phone-3"}, headers=alice
        ).status_code
        == 200
    )
    got = client.get(f"{API}/devices/phone-3/known-folders", headers=alice).json()
    assert got["folders"] == {} and got["volumes"] == []


def test_the_security_manager_reads_what_the_device_reported(world):
    app, client, _uid, alice, _ = world
    assert client.post(f"{API}/devices/phone-1/known-folders", json=REPORT, headers=alice).status_code == 200
    security = app.state.context.orchestrator.security_manager
    known = client.portal.call(security._device_known, "phone-1")
    assert known["downloads"] == "/storage/emulated/0/Download"
    assert client.portal.call(security._device_known, "nobody") == {}
