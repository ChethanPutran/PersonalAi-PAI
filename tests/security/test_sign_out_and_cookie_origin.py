"""ISS-0443: sign out ends a session on the server; a cookie-signed request that changes something must come from a
page of this server (sibling sub-domains are the same "site" for SameSite)."""

import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.api.csrf import cookie_request_allowed, public_host
from pai.security.audit.models import AuditEventType
from pai.security.tokens.auth import JWT_ALGORITHM, _signing_secret, login_token_claims
from pai.server.factory import create_application

PASSWORD = "correct-horse-1"


def bearer(token):
    return {"Authorization": "Bearer " + token}


def signup(client, email):
    r = client.post("/api/v1/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code in (200, 201), r.text
    return r.json()["access_token"], r.json()["user_id"]


def login(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("signout")))
    with TestClient(app) as client:
        signup(client, "root@example.com")  # the first account is the admin
        yield client, app


# ---- sign out --------------------------------------------------------------------------------------------------


def test_new_login_tokens_carry_an_id():
    from pai.security.tokens.auth import create_access_token

    a, b = create_access_token("u1"), create_access_token("u1")
    assert login_token_claims(a)[1] and login_token_claims(a)[1] != login_token_claims(b)[1]
    assert login_token_claims("garbage") == (0, None, 0)


def test_logout_ends_this_session_only_and_survives_a_fresh_guard(world):
    client, app = world
    _t, _uid = signup(client, "bob@example.com")
    a, b = login(client, "bob@example.com"), login(client, "bob@example.com")
    r = client.post("/api/v1/auth/logout", headers=bearer(a))
    assert r.status_code == 200 and r.json() == {"ok": True, "revoked": True}
    assert "access_token=" in r.headers.get("set-cookie", "")  # the cookie is cleared
    refused = client.get("/api/v1/auth/me", headers=bearer(a))
    assert refused.status_code == 401 and refused.json()["code"] == "login_revoked"
    assert client.get("/api/v1/auth/me", headers=bearer(b)).status_code == 200
    # Another server process (or this one after a restart) reads the revocation from the database.
    app.state.context.login_guard = None
    assert client.get("/api/v1/auth/me", headers=bearer(a)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=bearer(b)).status_code == 200


def test_a_token_from_before_ids_cannot_be_ended_alone_but_logout_all_ends_it(world):
    client, app = world
    _t, uid = signup(client, "carol@example.com")
    now = datetime.now(UTC)
    old = jwt.encode(
        {"sub": uid, "iat": int(now.timestamp()) - 5, "exp": int((now + timedelta(hours=1)).timestamp())},
        _signing_secret(),
        algorithm=JWT_ALGORITHM,
    )
    assert client.post("/api/v1/auth/logout", headers=bearer(old)).json()["revoked"] is False
    assert client.get("/api/v1/auth/me", headers=bearer(old)).status_code == 200
    current = login(client, "carol@example.com")
    time.sleep(1.1)  # tokens carry whole seconds
    other = login(client, "carol@example.com")
    r = client.post("/api/v1/auth/logout-all", headers=bearer(other))
    assert r.status_code == 200 and r.json()["revoked"] is True
    for token in (old, current, other):
        assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=bearer(login(client, "carol@example.com"))).status_code == 200
    events = app.state.context.orchestrator.security_manager.audit_logger.repository.query(limit=10_000)
    assert any(e.event_type == AuditEventType.SESSIONS_ENDED and e.user_id == uid for e in events)


def test_logout_needs_a_session(world):
    client, _app = world
    assert client.post("/api/v1/auth/logout").status_code == 401


# ---- the cookie must come from a page of this server --------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "headers", "allowed"),
    [
        ("GET", {}, True),
        ("HEAD", {"origin": "https://evil.chethan.dev"}, True),
        ("POST", {"origin": "https://pai.chethan.dev"}, True),
        ("POST", {"origin": "https://PAI.chethan.dev"}, True),
        ("POST", {"referer": "https://pai.chethan.dev/settings"}, True),
        ("POST", {"origin": "https://evil.chethan.dev"}, False),
        ("POST", {"origin": "null"}, False),
        ("POST", {}, False),
        ("DELETE", {"referer": "https://pai.chethan.dev.evil.com/x"}, False),
        ("PUT", {"origin": "https://evil.chethan.dev", "referer": "https://pai.chethan.dev/"}, False),
    ],
)
def test_cookie_request_allowed(method, headers, allowed):
    assert cookie_request_allowed(method, headers, ("pai.chethan.dev", None)) is allowed


def test_public_host_comes_from_the_running_settings():
    class Ctx:
        running_settings = {"integrations": {"public_base_url": "https://PAI.chethan.dev"}}

    assert public_host(Ctx()) == "pai.chethan.dev"
    assert public_host(object()) is None


def test_a_cookie_post_from_another_site_is_refused_but_bearer_and_same_origin_pass(world):
    client, _app = world
    signup(client, "dave@example.com")
    token = login(client, "dave@example.com")
    cookie = {"Cookie": f"access_token={token}"}
    assert client.get("/api/v1/auth/me", headers=cookie).status_code == 200  # reading needs no origin
    foreign = client.post("/api/v1/auth/logout", headers={**cookie, "Origin": "https://evil.chethan.dev"})
    assert foreign.status_code == 403 and foreign.json()["code"] == "cross_site_request"
    no_origin = client.post("/api/v1/auth/logout", headers=cookie)
    assert no_origin.status_code == 403
    assert client.get("/api/v1/auth/me", headers=bearer(token)).status_code == 200  # nothing was signed out
    other = login(client, "dave@example.com")
    with_bearer = client.post("/api/v1/auth/logout", headers={**bearer(other), "Origin": "https://evil.chethan.dev"})
    assert with_bearer.status_code == 200  # another site cannot make a browser add the header
    same = client.post("/api/v1/auth/logout", headers={**cookie, "Origin": "http://testserver"})
    assert same.status_code == 200 and same.json()["revoked"] is True


def test_the_login_cookie_is_strict(world):
    client, _app = world
    signup(client, "erin@example.com")
    r = client.post("/api/v1/auth/login", json={"email": "erin@example.com", "password": PASSWORD})
    assert "samesite=strict" in r.headers["set-cookie"].lower()
