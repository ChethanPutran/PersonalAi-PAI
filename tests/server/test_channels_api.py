"""HTTP and WebSocket level, on the real app with a real device socket: the switch, create (Gate A/B), tickets, the
subscriber stream, closing, and who may do what."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402

from pai.server.factory import create_application  # noqa: E402

DEVICE = {"name": "Work laptop", "device_type": "desktop", "app_version": "1.0.0", "runtime_version": "1.0.0",
          "platform": "linux", "platform_version": "6", "os_version": "6.1", "architecture": "x86_64"}
API = "/api/v1"
PATH = {"path": "/home/u/train.log"}


def signup(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    token = r.json()["access_token"]
    return {"Authorization": "Bearer " + token}, token


def add_device(client, headers):
    r = client.post(f"{API}/devices/register", json={"device": DEVICE}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["device_id"]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("chan")))
    with TestClient(app) as client:
        alice, atoken = signup(client, "alice@example.com")
        mallory, mtoken = signup(client, "mallory@example.com")
        dev = add_device(client, alice)
        client.app.state.context.channels._has_files_plugin = None        # the Files plugin check has its own tests
        yield client, alice, atoken, mallory, dev


def recv_until(ws, type_, limit=20):
    for _ in range(limit):
        m = ws.receive_json()
        if m.get("type") == type_:
            return m
    raise AssertionError(f"no {type_} frame")


def agent_ready(ws, kinds=("log.tail/1",)):
    """The device says what it can produce; the ping/pong round trip proves the server processed it (frames are in order)."""
    ws.send_json({"type": "event", "event": "agent_ready", "channels": list(kinds)})
    ws.send_json({"type": "ping"})
    recv_until(ws, "pong")


def set_switch(client, headers, dev, on):
    r = client.put(f"{API}/devices/{dev}/log-streaming", json={"allow_log_streaming": on}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def stream_url(cid, ticket, from_seq=0):
    return f"{API}/channels/{cid}/stream?ticket={ticket}&from_seq={from_seq}"


def data_frame(cid, batch, *texts, **extra):
    return {"type": "channel.data", "channel_id": cid, "batch": batch, "items": [{"text": t, "ts": 1.0} for t in texts], **extra}


# ============================================================ the switch
def test_streaming_switch_is_off_by_default_owner_only_and_audited(world):
    client, alice, _, mallory, dev = world
    assert client.get(f"{API}/devices/{dev}/log-streaming", headers=alice).json()["allow_log_streaming"] is False
    for call in (lambda: client.get(f"{API}/devices/{dev}/log-streaming", headers=mallory),
                 lambda: client.put(f"{API}/devices/{dev}/log-streaming", json={"allow_log_streaming": True}, headers=mallory)):
        assert call().status_code == 404
    assert client.get(f"{API}/devices/{dev}/log-streaming", headers=alice).json()["allow_log_streaming"] is False
    assert client.put(f"{API}/devices/{dev}/log-streaming", json={"allow_log_streaming": True}).status_code == 401
    assert client.put(f"{API}/devices/{dev}/log-streaming", json={"allow_log_streaming": "maybe"}, headers=alice).status_code == 422
    set_switch(client, alice, dev, True)
    assert client.get(f"{API}/account/devices", headers=alice).json()["devices"][0]["allow_log_streaming"] is True
    set_switch(client, alice, dev, False)


def test_the_device_is_told_its_switches_on_connect_and_on_every_change(world):
    client, alice, atoken, _, dev = world
    set_switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as ws:
        connected = recv_until(ws, "connected")
        assert connected["device_switches"] == {"allow_log_streaming": True, "allow_terminal": False,
                                           "allow_resource_reporting": True}      # on by default
        set_switch(client, alice, dev, False)
        pushed = recv_until(ws, "device.switches")
        assert pushed["device_switches"] == {"allow_log_streaming": False}
    set_switch(client, alice, dev, False)


# ============================================================ create
def create(client, headers, dev, **kw):
    body = {"device_id": dev, "kind": "log.tail", "params": PATH, **kw}
    return client.post(f"{API}/channels", json=body, headers={**headers, "X-PAI-Device-Id": dev})


def test_create_needs_login_and_refuses_other_peoples_devices_with_plain_messages(world):
    client, alice, atoken, mallory, dev = world
    assert client.post(f"{API}/channels", json={"device_id": dev, "params": PATH}).status_code == 401
    assert create(client, mallory, dev).status_code == 404                                # not yours
    assert client.post(f"{API}/channels", json={"device_id": dev, "bogus": 1}, headers=alice).status_code == 422
    r = create(client, alice, dev)                                                        # offline: no socket yet
    assert r.status_code == 409 and "offline" in r.json()["detail"]
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as ws:
        recv_until(ws, "connected")
        set_switch(client, alice, dev, True)
        r = create(client, alice, dev)                                                    # the agent never said what it can do
        assert r.status_code == 409 and "update PAI" in r.json()["detail"]
        agent_ready(ws)
        set_switch(client, alice, dev, False)
        r = create(client, alice, dev)
        assert r.status_code == 409 and "log streaming is turned off on Work laptop" in r.json()["detail"]
        set_switch(client, alice, dev, True)
        agent_ready(ws)
        r = client.post(f"{API}/channels", json={"device_id": dev, "params": PATH}, headers=alice)   # from outside: remote use is off
        assert r.status_code == 403
    set_switch(client, alice, dev, False)


# ============================================================ the whole path
def test_start_ticket_stream_data_and_close(world):
    client, alice, atoken, mallory, dev = world
    set_switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as device:
        recv_until(device, "connected")
        agent_ready(device)
        r = create(client, alice, dev)
        assert r.status_code == 201, r.text
        ch = r.json()
        cid = ch["id"]
        assert ch["state"] == "requested" and "user_id" not in ch
        assert client.get(f"{API}/channels/{cid}", headers=mallory).status_code == 404
        assert client.delete(f"{API}/channels/{cid}", headers=mallory).status_code == 404
        assert client.post(f"{API}/channels/{cid}/ticket", headers=mallory).status_code == 404
        assert [c["id"] for c in client.get(f"{API}/channels", headers=alice).json()["channels"]] == [cid]
        assert client.get(f"{API}/channels", headers=mallory).json()["channels"] == []

        ticket = client.post(f"{API}/channels/{cid}/ticket", headers=alice).json()["ticket"]
        with client.websocket_connect(stream_url(cid, ticket)) as sub:
            hello = sub.receive_json()
            assert hello["type"] == "hello" and hello["kind"]["name"] == "log.tail" and hello["channel"]["id"] == cid
            opened = recv_until(device, "channel.open")                                   # the first attach started the reader
            assert opened["channel_id"] == cid and opened["requested_by_device"] == dev and opened["params"]["path"] == PATH["path"]
            device.send_json(data_frame(cid, 1, "step 1 loss 2.1", "step 2 loss 1.9"))
            got = []
            while len(got) < 2:
                m = sub.receive_json()
                if m["type"] == "data":
                    got += [i["text"] for i in m["items"]]
                    assert m["first_seq"] == 1
            assert got == ["step 1 loss 2.1", "step 2 loss 1.9"]
            assert [c["id"] for c in client.get(f"{API}/devices/{dev}/channels", headers=alice).json()["channels"]] == [cid]
            assert client.get(f"{API}/devices/{dev}/channels", headers=mallory).status_code == 404

            # the ticket is single use, even for the right channel and user
            with pytest.raises(WebSocketDisconnect) as e:
                with client.websocket_connect(stream_url(cid, ticket)) as again:
                    again.receive_json()
            assert e.value.code == 4401

            assert client.delete(f"{API}/channels/{cid}", headers=alice).json()["state"] == "closed"
            closed = recv_until(sub, "closed")
            assert closed["reason"] == "user_closed"
            assert recv_until(device, "channel.close")["reason"] == "user_closed"

        # a new viewer can resume a closed channel only to be told it is closed
        t2 = client.post(f"{API}/channels/{cid}/ticket", headers=alice)
        assert t2.status_code in (200, 410)
    set_switch(client, alice, dev, False)


def test_the_login_token_never_works_as_a_stream_credential_and_tickets_are_per_channel(world):
    client, alice, atoken, mallory, dev = world
    set_switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as device:
        recv_until(device, "connected")
        agent_ready(device)
        a = create(client, alice, dev).json()["id"]
        b = create(client, alice, dev).json()["id"]
        for url in (f"{API}/channels/{a}/stream?token={atoken}", f"{API}/channels/{a}/stream",
                    f"{API}/channels/{a}/stream?ticket=garbage", f"{API}/channels/{a}/stream?ticket=x&from_seq=abc"):
            with pytest.raises(WebSocketDisconnect) as e:
                with client.websocket_connect(url) as ws:
                    ws.receive_json()
            assert e.value.code == 4401
        tb = client.post(f"{API}/channels/{b}/ticket", headers=alice).json()["ticket"]
        with pytest.raises(WebSocketDisconnect) as e:                                      # b's ticket on a
            with client.websocket_connect(stream_url(a, tb)) as ws:
                ws.receive_json()
        assert e.value.code == 4401
        for cid in (a, b):
            client.delete(f"{API}/channels/{cid}", headers=alice)
    set_switch(client, alice, dev, False)


def test_a_viewer_can_resume_with_from_seq_and_gets_the_missed_lines(world):
    client, alice, atoken, _, dev = world
    set_switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as device:
        recv_until(device, "connected")
        agent_ready(device)
        cid = create(client, alice, dev).json()["id"]
        t1 = client.post(f"{API}/channels/{cid}/ticket", headers=alice).json()["ticket"]
        with client.websocket_connect(stream_url(cid, t1)) as first:
            first.receive_json()
            recv_until(device, "channel.open")
            device.send_json(data_frame(cid, 1, "a", "b", "c"))
            recv_until(first, "data")
            t2 = client.post(f"{API}/channels/{cid}/ticket", headers=alice).json()["ticket"]
            with client.websocket_connect(stream_url(cid, t2, from_seq=3)) as second:
                assert second.receive_json()["type"] == "hello"
                m = recv_until(second, "data")
                assert m["first_seq"] == 3 and [i["text"] for i in m["items"]] == ["c"]
            t3 = client.post(f"{API}/channels/{cid}/ticket", headers=alice).json()["ticket"]
            with pytest.raises(WebSocketDisconnect) as e:                                  # ahead of what exists
                with client.websocket_connect(stream_url(cid, t3, from_seq=99)) as third:
                    third.receive_json()
            assert e.value.code == 4409
        client.delete(f"{API}/channels/{cid}", headers=alice)
    set_switch(client, alice, dev, False)


def test_turning_the_switch_off_closes_open_channels_and_tells_the_device(world):
    client, alice, atoken, _, dev = world
    set_switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as device:
        recv_until(device, "connected")
        agent_ready(device)
        cid = create(client, alice, dev).json()["id"]
        ticket = client.post(f"{API}/channels/{cid}/ticket", headers=alice).json()["ticket"]
        with client.websocket_connect(stream_url(cid, ticket)) as sub:
            sub.receive_json()
            recv_until(device, "channel.open")
            device.send_json(data_frame(cid, 1, "x"))
            recv_until(sub, "data")
            set_switch(client, alice, dev, False)
            assert recv_until(sub, "closed")["reason"] == "streaming_disabled"
            assert recv_until(device, "channel.close")["reason"] == "streaming_disabled"
        assert client.get(f"{API}/channels/{cid}", headers=alice).json()["close_reason"] == "streaming_disabled"


def test_a_device_cannot_inject_into_another_users_or_unknown_channels(world):
    client, alice, atoken, mallory, dev = world
    set_switch(client, alice, dev, True)
    with client.websocket_connect(f"{API}/devices/{dev}/ws?token={atoken}") as device:
        recv_until(device, "connected")
        agent_ready(device)
        cid = create(client, alice, dev).json()["id"]
        for junk in (data_frame("chn_ffffffffffffffff", 1, "x"), {"type": "channel.data", "channel_id": cid},
                     {"type": "channel.data", "channel_id": 5, "batch": 1, "items": []},
                     {"type": "channel.event", "channel_id": cid, "kind": "nonsense"}):
            device.send_json(junk)
        device.send_json({"type": "ping"})
        assert recv_until(device, "pong")["type"] == "pong"                                  # the socket and service survived
        assert client.get(f"{API}/channels/{cid}", headers=alice).json()["latest_seq"] == 0
        client.delete(f"{API}/channels/{cid}", headers=alice)
    set_switch(client, alice, dev, False)


# ============================================================ never an agent tool, never a capability
def test_channels_are_not_capabilities_and_agents_are_denied_the_prefix(world):
    client, alice, *_ = world
    from pai.agent.tools import DENY_PREFIXES, resolve_tool_patterns
    assert "channel." in DENY_PREFIXES
    router = client.app.state.context.orchestrator.capability_router
    registry = getattr(router, "builtin_registry", None) or getattr(router, "_builtin_registry", None)
    assert registry is not None and registry.list_all(), "could not reach the builtin registry"      # not a vacuous check
    ids = [c.id for c in registry.list_all()]
    assert any(i.startswith("watch.") for i in ids) and not [i for i in ids if i.startswith("channel.")]
    # even if one existed, no agent could be granted it
    from pai.agent.errors import AgentSpawnError
    with pytest.raises(AgentSpawnError):
        resolve_tool_patterns(["channel.*"], ["channel.open", "files.read"])
