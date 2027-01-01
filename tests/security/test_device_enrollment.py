"""Device enrollment + device-scoped tokens, on the real app."""

import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.devices.enrollment import mint_enrollment
from pai.security.tokens.auth import decode_access_token
from pai.security.tokens.device_scope import create_device_token, decode_device_token
from pai.server.factory import create_application

DEVICE = {
    "name": "cloud",
    "device_type": "server",
    "app_version": "1.0.0",
    "runtime_version": "1.0.0",
    "platform": "linux",
    "platform_version": "6",
    "os_version": "6.1",
    "architecture": "x86_64",
}
API = "/api/v1"


def signup(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return r.json()["user_id"], {"Authorization": "Bearer " + r.json()["access_token"]}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("enroll")))
    with TestClient(app) as client:
        alice_id, alice = signup(client, "alice@example.com")
        mallory_id, mallory = signup(client, "mallory@example.com")
        yield app, client, alice_id, alice, mallory_id, mallory


def mint(app, client, user_id, device_id):

    async def go():
        async with app.state.context.database.session() as s:
            return await mint_enrollment(s, user_id, device_id)

    return client.portal.call(go)


def enroll(client, secret):
    return client.post(f"{API}/devices/enroll", json={"enroll_token": secret})


def test_device_token_is_not_a_login_token():
    tok = create_device_token("u1", "d1")
    assert decode_access_token(tok) is None
    assert decode_device_token(tok) == ("u1", "d1")
    assert decode_device_token(create_device_token("u1", "d1", timedelta(seconds=-5))) is None


def test_enroll_is_single_use_and_rejects_garbage(world):
    app, client, uid, _, _, _ = world
    secret = mint(app, client, uid, "dev-single")
    first = enroll(client, secret)
    assert first.status_code == 200 and first.json()["device_id"] == "dev-single"
    assert enroll(client, secret).status_code == 401
    assert enroll(client, "pai_enr_nope").status_code == 401
    assert enroll(client, "").status_code == 401


def test_newer_secret_revokes_older_unused_one(world):
    app, client, uid, _, _, _ = world
    old = mint(app, client, uid, "dev-rev")
    new = mint(app, client, uid, "dev-rev")
    assert enroll(client, old).status_code == 401
    assert enroll(client, new).status_code == 200


def test_device_token_works_on_its_device_routes_only(world):
    app, client, uid, _, _, _ = world
    tok = enroll(client, mint(app, client, uid, "dev-scope")).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    reg = client.post(f"{API}/devices/register", json={"device": DEVICE, "device_id": "dev-scope"}, headers=h)
    assert reg.status_code == 200, reg.text
    assert reg.json()["device_id"] == "dev-scope"
    assert client.get(f"{API}/devices/dev-scope/remote-access", headers=h).status_code == 200
    # login-only surface: refused by the middleware
    for method, path in (
        ("GET", "/auth/me"),
        ("GET", "/tasks"),
        ("POST", "/chat"),
        ("GET", "/account/profile"),
        ("GET", "/devices/other-device/remote-access"),
        ("POST", "/devices/other/heartbeat"),
        ("PUT", "/devices/dev-scope/remote-access"),
        ("POST", "/tasks/t1/confirm"),
        ("GET", "/approvals"),
        ("POST", "/approvals/g1"),
        ("POST", "/devices/dev-scope/invoke"),
        ("GET", "/system/users/usage"),
    ):
        r = client.request(method, API + path, headers=h)
        assert r.status_code == 403 and r.json().get("code") == "device_scope", (method, path, r.status_code)


def test_device_token_cannot_register_another_device(world):
    app, client, uid, _, _, _ = world
    h = {"Authorization": "Bearer " + enroll(client, mint(app, client, uid, "dev-a")).json()["access_token"]}
    assert (
        client.post(f"{API}/devices/register", json={"device": DEVICE, "device_id": "dev-b"}, headers=h).status_code
        == 403
    )
    assert client.post(f"{API}/devices/register", json={"device": DEVICE}, headers=h).status_code == 403


def test_refresh_rotates_and_login_token_cannot_use_it(world):
    app, client, uid, alice, _, _ = world
    assert (
        client.post(
            f"{API}/devices/register", json={"device": DEVICE, "device_id": "dev-ref"}, headers=alice
        ).status_code
        == 200
    )
    tok = enroll(client, mint(app, client, uid, "dev-ref")).json()["access_token"]
    r = client.post(f"{API}/devices/token/refresh", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and decode_device_token(r.json()["access_token"]) == (uid, "dev-ref")
    assert client.post(f"{API}/devices/token/refresh", headers=alice).status_code == 403


def test_device_websocket_accepts_only_its_own_device(world):
    app, client, uid, _, _, _ = world
    tok = enroll(client, mint(app, client, uid, "dev-ws")).json()["access_token"]
    with client.websocket_connect(f"{API}/devices/other-dev/ws?token={tok}") as ws:
        assert ws.receive_json()["code"] == "invalid_token"


def test_a_device_token_may_read_one_catalog_entry_to_install_but_nothing_else_under_plugins():
    """An install starts with GET /plugins/{id}: refusing it made every install on a cloud server fail with a 403."""
    from pai.security.tokens.device_scope import device_path_allowed as ok

    assert ok("GET", f"{API}/plugins/files_server", "d1")
    assert ok("GET", f"{API}/plugins/files_server/manifest.json", "d1")
    for method, path in (
        ("POST", "/plugins/files_server/install"),
        ("DELETE", "/plugins/files_server"),
        ("POST", "/plugins/files_server/enable"),
        ("GET", "/plugins/files_server/config"),
        ("GET", "/plugins/system/status"),
    ):
        assert not ok(method, API + path, "d1"), (method, path)


def test_refresh_refused_after_the_device_is_deleted(world):
    app, client, uid, alice, _, _ = world
    assert (
        client.post(
            f"{API}/devices/register", json={"device": DEVICE, "device_id": "dev-gone"}, headers=alice
        ).status_code
        == 200
    )
    tok = enroll(client, mint(app, client, uid, "dev-gone")).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.post(f"{API}/devices/token/refresh", headers=h).status_code == 200
    assert client.delete(f"{API}/devices/dev-gone", headers=alice).status_code == 204
    assert client.post(f"{API}/devices/token/refresh", headers=h).status_code == 401


def test_refresh_refused_for_a_device_that_never_existed(world):
    _, client, uid, _, _, _ = world
    tok = create_device_token(uid, "never-registered")
    assert client.post(f"{API}/devices/token/refresh", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


def _register(client, headers, device_id):
    return client.post(f"{API}/devices/register", json={"device": DEVICE, "device_id": device_id}, headers=headers)


def test_a_deleted_devices_token_stops_working_at_once_and_stays_dead(world):
    import time

    app, client, uid, alice, _, _ = world
    assert _register(client, alice, "dev-revoked").status_code == 200
    tok = enroll(client, mint(app, client, uid, "dev-revoked")).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get(f"{API}/devices/dev-revoked/remote-access", headers=h).status_code == 200
    assert client.delete(f"{API}/devices/dev-revoked", headers=alice).status_code == 204

    r = client.get(f"{API}/devices/dev-revoked/remote-access", headers=h)
    assert r.status_code == 401 and r.json()["code"] == "device_revoked"
    assert _register(client, h, "dev-revoked").status_code == 401  # it cannot bring itself back
    assert _register(client, alice, "dev-revoked").status_code == 200  # the owner re-registers the device ...
    assert (
        client.get(f"{API}/devices/dev-revoked/remote-access", headers=h).status_code == 401
    )  # ... the old token stays dead
    with client.websocket_connect(f"{API}/devices/dev-revoked/ws?token={tok}") as ws:
        assert ws.receive_json()["code"] == "invalid_token"

    time.sleep(1.1)  # a new enrollment issues a later token
    new = enroll(client, mint(app, client, uid, "dev-revoked")).json()["access_token"]
    assert (
        client.get(f"{API}/devices/dev-revoked/remote-access", headers={"Authorization": f"Bearer {new}"}).status_code
        == 200
    )


def test_a_device_token_for_a_device_that_does_not_exist_yet_may_only_register(world):
    app, client, uid, _, _, _ = world
    tok = enroll(client, mint(app, client, uid, "dev-new")).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    r = client.get(f"{API}/devices/dev-new/remote-access", headers=h)
    assert r.status_code == 401 and r.json()["code"] == "device_revoked"
    assert _register(client, h, "dev-new").status_code == 200
    assert client.get(f"{API}/devices/dev-new/remote-access", headers=h).status_code == 200


def test_a_device_token_of_another_users_device_is_refused(world):
    _app, client, uid, _alice, _mallory_id, mallory = world
    assert _register(client, mallory, "dev-mallory").status_code == 200
    tok = create_device_token(uid, "dev-mallory")  # signed for alice, device is mallory's
    r = client.get(f"{API}/devices/dev-mallory/remote-access", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 401 and r.json()["code"] == "device_revoked"


def test_a_device_token_sees_only_its_own_device_in_user_wide_listings(world):
    """ISS-0194: /account/devices, /plugins/updates and /plugins/operations are narrowed to the token's device."""
    app, client, uid, alice, _, _ = world
    assert _register(client, alice, "scope-a").status_code == 200
    assert _register(client, alice, "scope-b").status_code == 200
    tok = enroll(client, mint(app, client, uid, "scope-a")).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    ids = [d["id"] for d in client.get(f"{API}/account/devices", headers=h).json()["devices"]]
    assert ids == ["scope-a"]
    login_ids = {d["id"] for d in client.get(f"{API}/account/devices", headers=alice).json()["devices"]}
    assert {"scope-a", "scope-b"} <= login_ids  # a login token still sees every device
    own = client.get(f"{API}/plugins/updates", headers=h)
    assert own.status_code == 200 and set(own.json()["devices"]) <= {"scope-a"}
    assert client.get(f"{API}/plugins/updates?device_id=scope-b", headers=h).status_code == 403
    assert client.get(f"{API}/plugins/operations?device_id=scope-b", headers=h).status_code == 403
    assert client.get(f"{API}/plugins/operations", headers=h).status_code == 200


def test_the_document_index_pseudo_device_id_cannot_be_registered(world):
    """ISS-0074: "server" names the user's own uploads in the document index, so no device may take it."""
    _, client, _, alice, _, _ = world
    assert _register(client, alice, "server").status_code == 400


def new_code(client, headers, device_id=None):
    return client.post(f"{API}/devices/enrollment-token", json={"device_id": device_id}, headers=headers)


def test_the_owner_gets_a_code_for_a_new_device_and_again_for_the_same_one(world):
    _, client, uid, alice, _, _ = world
    code = new_code(client, alice)
    assert code.status_code == 200 and code.json()["expires_in_minutes"] == 15
    token = enroll(client, code.json()["enroll_token"]).json()
    assert (token["user_id"], token["device_id"]) == (uid, code.json()["device_id"])
    h = {"Authorization": f"Bearer {token['access_token']}"}
    device_id = token["device_id"]
    assert client.post(f"{API}/devices/register", json={"device": DEVICE, "device_id": device_id}, headers=h).is_success
    again = new_code(client, alice, device_id)
    assert again.json()["device_id"] == device_id and enroll(client, again.json()["enroll_token"]).status_code == 200
    assert new_code(client, h, device_id).status_code in (401, 403)  # a device cannot make codes


def test_nobody_gets_a_code_for_someone_elses_or_an_unknown_device(world):
    _, client, _, alice, _, mallory = world
    token = enroll(client, new_code(client, alice).json()["enroll_token"]).json()
    h = {"Authorization": f"Bearer {token['access_token']}"}
    client.post(f"{API}/devices/register", json={"device": DEVICE, "device_id": token["device_id"]}, headers=h)
    assert new_code(client, mallory, token["device_id"]).status_code == 404
    assert new_code(client, alice, "nope").status_code == 404
    assert client.post(f"{API}/devices/enrollment-token", json={}).status_code == 401
