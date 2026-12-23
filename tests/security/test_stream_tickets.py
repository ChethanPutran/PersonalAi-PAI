"""ISS-0442: streams are opened with a header or a single-use ticket, not the login token in the URL.

The 7-day login token used to travel as ``?token=`` on every WebSocket and on the SSE task stream, where proxies, access
logs and browser history keep it. ``POST /auth/stream-ticket`` trades the token (sent as a header) for a 60-second
single-use ticket; native clients send ``Authorization: Bearer`` on the WebSocket itself. ``?token=`` still works on
WebSockets only while the deprecated ``allow_token_in_url`` switch is on.
"""

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.channels.tickets import TicketStore
from pai.server.factory import create_application

STREAM = "/api/v1/tasks/s-ticket/stream"


def signup(client, email):
    r = client.post("/api/v1/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return r.json()["access_token"]


def bearer(token):
    return {"Authorization": "Bearer " + token}


def ticket(client, token):
    r = client.post("/api/v1/auth/stream-ticket", headers=bearer(token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["expires_in"] == 60 and body["ticket"] and body["ticket"] != token
    return body["ticket"]


def refused(client, url, **kw):
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(url, **kw) as ws:
            ws.receive_text()
    return closed.value.code


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("tickets")))
    with TestClient(app) as client:
        signup(client, "root@example.com")  # the first account (admin)
        yield client


def test_redeem_any_is_single_use_and_expires():
    now = [100.0]
    store = TicketStore(ttl_s=60.0, clock=lambda: now[0])
    t = store.issue("u1", "login@5")
    assert store.redeem_any(t) == ("u1", "login@5")
    assert store.redeem_any(t) is None  # used up
    late = store.issue("u1", "login@5")
    now[0] += 61
    assert store.redeem_any(late) is None  # expired
    assert store.redeem_any("") is None and store.redeem_any("x" * 500) is None


def test_a_ticket_needs_a_signed_in_caller(world):
    assert world.post("/api/v1/auth/stream-ticket").status_code == 401
    assert world.post("/api/v1/auth/stream-ticket", headers=bearer("garbage")).status_code == 401


def test_a_ticket_opens_one_websocket_once(world):
    token = signup(world, "amy@example.com")
    t = ticket(world, token)
    with world.websocket_connect(f"{STREAM}?ticket={t}"):
        pass  # accepted
    assert refused(world, f"{STREAM}?ticket={t}") in (4401, 4001)  # single use


@pytest.mark.parametrize("path", ["/api/v1/voice/stream", "/api/v1/chat/s-ben/stream", "/api/v1/tasks/s-ben/stream"])
def test_every_login_socket_takes_a_ticket_and_a_header(world, path):
    token = signup(world, f"ben{abs(hash(path)) % 1000}@example.com")
    with world.websocket_connect(f"{path}?ticket={ticket(world, token)}"):
        pass
    with world.websocket_connect(path, headers=bearer(token)):
        pass
    assert refused(world, f"{path}?ticket=not-a-ticket") in (4401, 4001)


def test_a_ticket_dies_with_its_login(world):
    token = signup(world, "cleo@example.com")
    t = ticket(world, token)
    time.sleep(1.1)  # tokens issued in the second of the change survive it (documented one second window)
    r = world.post(
        "/api/v1/account/password",
        headers=bearer(token),
        json={"current_password": "correct-horse-1", "new_password": "another-pass-9"},
    )
    assert r.status_code == 200, r.text
    assert refused(world, f"{STREAM}?ticket={t}") in (4401, 4001)


def test_the_url_token_is_refused_once_the_owner_turns_it_off(world):
    token = signup(world, "dora@example.com")
    with world.websocket_connect(f"{STREAM}?token={token}"):
        pass  # still accepted by default: apps installed before ISS-0442
    auth = world.app.state.context.running_settings["security"]["authentication"]
    auth["allow_token_in_url"] = False
    try:
        assert refused(world, f"{STREAM}?token={token}") in (4401, 4001)
        with world.websocket_connect(STREAM, headers=bearer(token)):
            pass  # the header still works
        with world.websocket_connect(f"{STREAM}?ticket={ticket(world, token)}"):
            pass  # and so does a ticket
    finally:
        auth["allow_token_in_url"] = True


def test_the_device_socket_takes_a_header_and_a_ticket(world):
    token = signup(world, "eve@example.com")
    url = "/api/v1/devices/dev-eve-1/ws"
    for kw in ({"headers": bearer(token)}, {}):
        target = url if kw else f"{url}?ticket={ticket(world, token)}"
        with world.websocket_connect(target, **kw) as ws:
            first = ws.receive_json()
            # authenticated: the socket gets past auth (an unregistered device is told to register, not "invalid_token")
            assert first.get("code") != "invalid_token", first
    auth = world.app.state.context.running_settings["security"]["authentication"]
    auth["allow_token_in_url"] = False
    try:
        with world.websocket_connect(f"{url}?token={token}") as ws:
            assert ws.receive_json().get("code") == "missing_token"
    finally:
        auth["allow_token_in_url"] = True
