"""A login token dies with the account's credentials (F-SEC-A7): the guard on its own, then on the real app."""

import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.security.tokens.login_revocation import LoginTokenGuard
from pai.server.factory import create_application


class Users:
    def __init__(self):
        self.rows, self.calls, self.fail = {}, 0, False

    async def state_of(self, user_id):
        self.calls += 1
        if self.fail:
            raise RuntimeError("database down")
        return (user_id in self.rows), self.rows.get(user_id, 0)


def guard(users, **kw):
    now = [1000.0]
    g = LoginTokenGuard(users.state_of, clock=lambda: now[0], **kw)
    g.now = now
    return g


@pytest.mark.asyncio
async def test_a_token_is_current_until_a_later_revocation_and_the_answer_is_remembered_briefly():
    u = Users()
    u.rows["u1"] = 0
    g = guard(u, ttl=30)
    assert await g.is_current("u1", 500) and await g.is_current("u1", 500) and u.calls == 1
    u.rows["u1"] = 600  # password changed at 600
    g.now[0] += 31
    assert not await g.is_current("u1", 599)  # issued before: dead
    assert await g.is_current("u1", 600) and await g.is_current("u1", 700)  # the fresh token and a new login work


@pytest.mark.asyncio
async def test_a_deleted_account_and_forget():
    u = Users()
    u.rows["u1"] = 0
    g = guard(u)
    assert await g.is_current("u1", 500)
    del u.rows["u1"]
    assert await g.is_current("u1", 500)  # still remembered
    g.forget("u1")
    assert not await g.is_current("u1", 500)  # gone at once after forget
    assert not await g.is_current("ghost", 500)


@pytest.mark.asyncio
async def test_a_lookup_that_fails_raises_and_never_answers_yes():
    u = Users()
    u.fail = True
    with pytest.raises(RuntimeError):
        await guard(u).is_current("u1", 500)


@pytest.mark.asyncio
async def test_login_token_is_current_fails_closed():
    from types import SimpleNamespace

    from pai.security.tokens.auth import create_access_token
    from pai.security.tokens.login_revocation import login_token_is_current

    u = Users()
    u.fail = True
    ctx = SimpleNamespace(login_guard=LoginTokenGuard(u.state_of))
    assert await login_token_is_current(ctx, "u1", create_access_token("u1")) is False


# ---- the real app ----------------------------------------------------------------------------------------------


def signup(client, email):
    r = client.post("/api/v1/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return r.json()["access_token"], r.json()["user_id"]


def bearer(token):
    return {"Authorization": "Bearer " + token}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("revoke")))
    with TestClient(app) as client:
        yield client


def test_changing_the_password_ends_every_older_session_but_not_the_one_that_changed_it(world):
    client = world
    _admin_token, _ = signup(client, "root@example.com")  # the first account is the admin
    old, _ = signup(client, "bob@example.com")
    assert client.get("/api/v1/account/profile", headers=bearer(old)).status_code == 200
    time.sleep(1.1)  # tokens carry whole seconds
    r = client.post(
        "/api/v1/account/password",
        headers=bearer(old),
        json={"current_password": "correct-horse-1", "new_password": "another-pass-9"},
    )
    assert r.status_code == 200 and r.json()["access_token"]
    refused = client.get("/api/v1/account/profile", headers=bearer(old))
    assert refused.status_code == 401 and refused.json()["code"] == "login_revoked"
    assert client.get("/api/v1/account/profile", headers=bearer(r.json()["access_token"])).status_code == 200
    login = client.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": "another-pass-9"})
    assert client.get("/api/v1/account/profile", headers=bearer(login.json()["access_token"])).status_code == 200


def test_an_admin_reset_and_an_admin_delete_end_the_sessions(world):
    client = world
    _admin, _ = signup(client, "root2@example.com")
    victim, victim_id = signup(client, "carol@example.com")
    victim2, victim2_id = signup(client, "dave@example.com")
    admin_login = client.post("/api/v1/auth/login", json={"email": "root@example.com", "password": "correct-horse-1"})
    admin_h = bearer(admin_login.json()["access_token"])
    time.sleep(1.1)
    assert (
        client.patch(
            f"/api/v1/system/users/{victim_id}", headers=admin_h, json={"password": "reset-pass-77"}
        ).status_code
        == 200
    )
    assert client.get("/api/v1/account/profile", headers=bearer(victim)).status_code == 401
    assert client.get("/api/v1/account/profile", headers=bearer(victim2)).status_code == 200
    assert client.delete(f"/api/v1/system/users/{victim2_id}", headers=admin_h).status_code == 204
    gone = client.get("/api/v1/account/profile", headers=bearer(victim2))
    assert gone.status_code == 401 and gone.json()["code"] == "login_revoked"


def test_every_token_websocket_refuses_a_login_from_before_a_password_change(world):
    """ISS-0429: the voice and task-stream sockets decoded the token without the revocation check, so a stolen token
    kept opening them for its whole life after the password was changed."""
    from starlette.websockets import WebSocketDisconnect

    client = world
    signup(client, "root3@example.com")
    old, _ = signup(client, "erin@example.com")
    time.sleep(1.1)
    r = client.post(
        "/api/v1/account/password",
        headers=bearer(old),
        json={"current_password": "correct-horse-1", "new_password": "another-pass-9"},
    )
    fresh = r.json()["access_token"]
    for path in ("/api/v1/voice/stream", "/api/v1/tasks/s-erin/stream", "/api/v1/chat/s-erin/stream"):
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect(f"{path}?token={old}") as ws:
                ws.receive_text()
        assert closed.value.code in (4401, 4001), (path, closed.value.code)
    with client.websocket_connect(f"/api/v1/tasks/s-erin/stream?token={fresh}"):
        pass  # the new token still opens it


def test_no_websocket_route_decodes_a_login_token_on_its_own():
    """Every login socket goes through ``authenticate_stream`` (header, single-use ticket, or the deprecated ``?token=``
    behind its switch; signature, expiry AND revocation each way), so a new socket cannot forget the revocation check or
    read the token from its URL on its own (ISS-0434, ISS-0442). The device socket also takes device tokens and checks
    both itself; the terminal and channel sockets take only their own tickets."""
    routes = Path(__file__).resolve().parents[2] / "src" / "pai" / "api" / "routes"
    sockets = {f.name: f.read_text() for f in routes.glob("*.py") if ".websocket(" in f.read_text()}
    assert sockets, "no WebSocket routes found"
    offenders = [
        name
        for name, text in sockets.items()
        if name != "devices.py"  # device + login tokens; runs login_token_is_current itself
        and ("decode_access_token" in text or 'query_params.get("token")' in text)
    ]
    assert offenders == []
    for name in ("chat.py", "agents.py", "tasks.py", "voice.py"):
        assert "authenticate_stream(" in sockets[name], name


def test_a_token_without_an_expiry_is_refused(world):
    from pai.security.tokens import auth

    token = jwt.encode(
        {"sub": "someone", "iat": int(datetime.now(UTC).timestamp())},
        auth._signing_secret(),
        algorithm=auth.JWT_ALGORITHM,
    )
    assert auth.decode_access_token(token) is None
    ok = jwt.encode(
        {"sub": "someone", "exp": int((datetime.now(UTC) + timedelta(hours=1)).timestamp())},
        auth._signing_secret(),
        algorithm=auth.JWT_ALGORITHM,
    )
    assert auth.decode_access_token(ok) == "someone"


def test_the_last_administrator_cannot_be_demoted(tmp_path):
    """ISS-0101: an admin cannot remove the last admin's rights (their own included); with two admins one can step down."""
    with TestClient(create_application(isolated_config(tmp_path))) as client:
        token, admin_id = signup(client, "only@example.com")  # the first account is the admin
        h = bearer(token)
        url = f"/api/v1/system/users/{admin_id}"
        assert client.patch(url, headers=h, json={"is_admin": False}).status_code == 409
        made = client.post(
            "/api/v1/system/users", headers=h, json={"email": "two@example.com", "password": "correct-horse-1", "is_admin": True}
        )
        assert made.status_code == 201
        assert client.patch(url, headers=h, json={"is_admin": False}).status_code == 200
