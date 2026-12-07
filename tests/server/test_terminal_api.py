"""The live terminal on the real app with a real device socket: the switch, the password gate, tickets, the relay in both
directions, and every way a session must end."""
import base64
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402

from pai.server.factory import create_application  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
from test_channels_api import API, add_device, recv_until, signup  # noqa: E402

PASSWORD = "correct-horse-1"


@pytest.fixture()
def world(tmp_path):
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:
        alice, atoken = signup(client, "alice@example.com")
        mallory, _ = signup(client, "mallory@example.com")
        dev = add_device(client, alice)
        yield client, alice, atoken, mallory, dev


def switch(client, headers, dev, on):
    r = client.put(f"{API}/devices/{dev}/terminal-access", json={"allow_terminal": on}, headers=headers)
    assert r.status_code == 200, r.text


def open_session(client, headers, dev, password=PASSWORD):
    return client.post(f"{API}/terminal/sessions", json={"device_id": dev, "password": password}, headers=headers)


def test_switch_is_off_by_default_owner_only_and_pushed_to_the_device(world):
    client, alice, atoken, mallory, dev = world
    assert client.get(f"{API}/devices/{dev}/terminal-access", headers=alice).json()["allow_terminal"] is False
    assert client.get(f"{API}/devices/{dev}/terminal-access", headers=mallory).status_code == 404
    assert client.put(f"{API}/devices/{dev}/terminal-access", json={"allow_terminal": True}, headers=mallory).status_code == 404
    assert client.put(f"{API}/devices/{dev}/terminal-access", json={"allow_terminal": True}).status_code == 401
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as ws:
        assert recv_until(ws, "connected")["device_switches"]["allow_terminal"] is False
        switch(client, alice, dev, True)
        assert recv_until(ws, "device.switches")["device_switches"] == {"allow_terminal": True}


def test_opening_needs_the_switch_the_password_and_ownership(world):
    client, alice, atoken, mallory, dev = world
    assert open_session(client, alice, dev).status_code == 403                      # switch off
    assert open_session(client, mallory, dev).status_code == 404                    # not yours: looks like it does not exist
    assert client.post(f"{API}/terminal/sessions", json={"device_id": dev, "password": "x"}).status_code == 401
    switch(client, alice, dev, True)
    assert open_session(client, alice, dev).status_code == 409                      # offline
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as ws:
        recv_until(ws, "connected")
        r = open_session(client, alice, dev, "wrong-password")
        assert r.status_code == 403 and "password" in r.json()["detail"].lower()
        assert open_session(client, alice, dev).status_code == 201


def test_too_many_wrong_passwords_lock_the_account_for_a_while(world):
    client, alice, atoken, _, dev = world
    switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as ws:
        recv_until(ws, "connected")
        codes = [open_session(client, alice, dev, "nope").status_code for _ in range(5)]
        assert codes == [403] * 5
        assert open_session(client, alice, dev).status_code == 429                  # even the right password now


def test_relay_both_ways_and_it_ends_when_the_shell_exits(world):
    client, alice, atoken, _, dev = world
    switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as dws:
        recv_until(dws, "connected")
        made = open_session(client, alice, dev).json()
        sid = made["session_id"]
        with client.websocket_connect(f"{API}/terminal/{sid}/stream?ticket={made['ticket']}&cols=100&rows=30") as vws:
            opened = recv_until(dws, "terminal.open")
            assert (opened["session_id"], opened["cols"], opened["rows"]) == (sid, 100, 30)
            dws.send_json({"type": "terminal.ready", "session_id": sid})
            assert vws.receive_json() == {"type": "ready"}
            vws.send_json({"type": "input", "data": "ls\n"})
            assert recv_until(dws, "terminal.input")["data"] == "ls\n"
            vws.send_json({"type": "resize", "cols": 120, "rows": 40})
            assert recv_until(dws, "terminal.resize")["cols"] == 120
            out = base64.b64encode(b"hello\r\n").decode()
            dws.send_json({"type": "terminal.output", "session_id": sid, "data": out})
            assert vws.receive_json() == {"type": "output", "data": out}
            dws.send_json({"type": "terminal.exit", "session_id": sid, "code": 0, "reason": "the shell ended"})
            assert vws.receive_json()["type"] == "exit"


def test_the_ticket_is_single_use_and_the_login_token_is_no_ticket(world):
    client, alice, atoken, _, dev = world
    switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as dws:
        recv_until(dws, "connected")
        made = open_session(client, alice, dev).json()
        sid = made["session_id"]
        for bad in (atoken, "garbage"):
            with pytest.raises(WebSocketDisconnect) as exc:
                with client.websocket_connect(f"{API}/terminal/{sid}/stream?ticket={bad}") as w:
                    w.receive_json()
            assert exc.value.code == 4401
        with client.websocket_connect(f"{API}/terminal/{sid}/stream?ticket={made['ticket']}"):
            pass
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"{API}/terminal/{sid}/stream?ticket={made['ticket']}") as again:
                again.receive_json()


def test_nobody_else_can_use_my_session_and_a_device_cannot_speak_for_another_session(world):
    client, alice, atoken, mallory, dev = world
    switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as dws:
        recv_until(dws, "connected")
        sid = open_session(client, alice, dev).json()["session_id"]
        assert client.post(f"{API}/terminal/sessions/{sid}/ticket", headers=mallory).status_code == 404
        assert client.delete(f"{API}/terminal/sessions/{sid}", headers=mallory).status_code == 404
        assert client.get(f"{API}/terminal/sessions", headers=mallory).json()["sessions"] == []
        assert len(client.get(f"{API}/terminal/sessions", headers=alice).json()["sessions"]) == 1
        assert client.delete(f"{API}/terminal/sessions/{sid}", headers=alice).status_code == 200


def test_turning_the_switch_off_ends_open_terminals_and_tells_the_device(world):
    client, alice, atoken, _, dev = world
    switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as dws:
        recv_until(dws, "connected")
        made = open_session(client, alice, dev).json()
        with client.websocket_connect(f"{API}/terminal/{made['session_id']}/stream?ticket={made['ticket']}") as vws:
            recv_until(dws, "terminal.open")
            switch(client, alice, dev, False)
            frame = vws.receive_json()
            assert frame["type"] == "exit" and "turned terminal access off" in frame["reason"]
            assert recv_until(dws, "terminal.close")["session_id"] == made["session_id"]


def test_a_viewer_that_leaves_closes_the_shell(world):
    client, alice, atoken, _, dev = world
    switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as dws:
        recv_until(dws, "connected")
        made = open_session(client, alice, dev).json()
        with client.websocket_connect(f"{API}/terminal/{made['session_id']}/stream?ticket={made['ticket']}") as vws:
            recv_until(dws, "terminal.open")
            dws.send_json({"type": "terminal.ready", "session_id": made["session_id"]})
            assert vws.receive_json() == {"type": "ready"}            # the viewer is fully attached
        assert recv_until(dws, "terminal.close")["session_id"] == made["session_id"]
        assert client.get(f"{API}/terminal/sessions", headers=alice).json()["sessions"] == []
