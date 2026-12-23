"""PAI-SEC-016: accounts that wait for admin approval, invite codes and the registration rate limit, through the API."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.security.registration.rules import MAX_PENDING_ACCOUNTS, REGISTER_ATTEMPTS_PER_ADDRESS
from pai.server.factory import create_application

API = "/api/v1"
PASSWORD = "correct-horse-1"


def _reg(c: TestClient, email: str, code: str | None = None):
    body = {"email": email, "password": PASSWORD}
    if code is not None:
        body["invite_code"] = code
    return c.post(f"{API}/auth/register", json=body)


def _login(c: TestClient, email: str):
    return c.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})


def _app(tmp_path, monkeypatch, *, allow: bool = True, approval: bool = False):
    cfg = isolated_config(tmp_path)
    monkeypatch.setattr(cfg.security.authentication, "allow_registration", allow)
    monkeypatch.setattr(cfg.security.authentication, "registration_approval", approval)
    return create_application(cfg)


def _admin(c: TestClient) -> dict[str, str]:
    """Register the bootstrap admin and return its auth header."""
    first = _reg(c, "boss@example.com")
    assert first.status_code == 200 and first.json()["is_admin"] is True
    return {"Authorization": f"Bearer {first.json()['access_token']}"}


@pytest.mark.parametrize(
    ("allow", "approval", "mode"),
    [(True, False, "open"), (True, True, "approval"), (False, False, "invite_only"), (False, True, "invite_only")],
)
def test_the_public_registration_route_says_how_accounts_are_taken(tmp_path, monkeypatch, allow, approval, mode):
    with TestClient(_app(tmp_path, monkeypatch, allow=allow, approval=approval)) as c:
        answer = c.get(f"{API}/auth/registration")
        assert answer.status_code == 200
        assert answer.json() == {"mode": mode}


def test_with_approval_on_a_new_account_waits_cannot_sign_in_and_works_once_approved(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch, approval=True)) as c:
        admin = _admin(c)  # the bootstrap account never waits

        waiting = _reg(c, "new@example.com")
        assert waiting.status_code == 202
        assert waiting.json() == {"pending_approval": True, "email": "new@example.com"}
        assert "access_token" not in waiting.json()

        refused = _login(c, "new@example.com")
        assert refused.status_code == 403 and refused.json()["detail"] == "account_pending"
        # A wrong password still answers like any wrong password: the state is told only to the account's owner.
        wrong = c.post(f"{API}/auth/login", json={"email": "new@example.com", "password": "not-the-password"})
        assert wrong.status_code == 401

        overview = c.get(f"{API}/admin/registrations", headers=admin).json()
        assert overview["mode"] == "approval"
        assert [p["email"] for p in overview["pending"]] == ["new@example.com"]
        users = c.get(f"{API}/system/users", headers=admin).json()
        assert {u["email"]: u["status"] for u in users} == {"boss@example.com": "active", "new@example.com": "pending"}

        feed = c.get(f"{API}/notifications", headers=admin).json()["items"]
        assert any(n["kind"] == "registration" and "new@example.com" in n["body"] for n in feed)

        user_id = overview["pending"][0]["id"]
        approved = c.post(f"{API}/admin/registrations/{user_id}/approve", headers=admin)
        assert approved.status_code == 200 and approved.json()["status"] == "active"
        assert _login(c, "new@example.com").status_code == 200
        assert c.get(f"{API}/admin/registrations", headers=admin).json()["pending"] == []
        # Approving again: nothing waits any more.
        assert c.post(f"{API}/admin/registrations/{user_id}/approve", headers=admin).status_code == 404


def test_rejecting_a_waiting_account_deletes_it(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch, approval=True)) as c:
        admin = _admin(c)
        assert _reg(c, "spam@example.com").status_code == 202
        user_id = c.get(f"{API}/admin/registrations", headers=admin).json()["pending"][0]["id"]
        assert c.delete(f"{API}/system/users/{user_id}", headers=admin).status_code == 204
        assert c.get(f"{API}/admin/registrations", headers=admin).json()["pending"] == []
        assert _login(c, "spam@example.com").status_code == 401


def test_an_invite_code_works_once_while_registration_is_closed_and_the_account_is_active(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch, allow=False)) as c:
        admin = _admin(c)
        assert _reg(c, "stranger@example.com").status_code == 403

        issued = c.post(f"{API}/admin/registrations/invites", json={"note": "for Sam"}, headers=admin)
        assert issued.status_code == 201
        code = issued.json()["code"]
        assert len(code) == 14 and code.count("-") == 2
        assert issued.json()["invite"]["state"] == "active"

        # Any case, without the dashes: still the same code.
        joined = _reg(c, "sam@example.com", code.replace("-", "").lower())
        assert joined.status_code == 200 and joined.json()["access_token"]

        again = _reg(c, "other@example.com", code)
        assert again.status_code == 400 and again.json()["detail"] == "invalid_invite_code"

        invites = c.get(f"{API}/admin/registrations", headers=admin).json()["invites"]
        assert invites[0]["state"] == "used" and invites[0]["used_by_email"] == "sam@example.com"
        assert "code" not in invites[0] and "code_hash" not in invites[0]


def test_an_invite_skips_the_approval_queue(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch, approval=True)) as c:
        admin = _admin(c)
        code = c.post(f"{API}/admin/registrations/invites", json={}, headers=admin).json()["code"]
        assert _reg(c, "friend@example.com", code).status_code == 200
        assert c.get(f"{API}/admin/registrations", headers=admin).json()["pending"] == []


def test_an_invite_for_one_address_refuses_another_and_a_wrong_code_is_refused_not_ignored(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch)) as c:  # open registration: a bad code must still be refused
        admin = _admin(c)
        code = c.post(f"{API}/admin/registrations/invites", json={"email": "Ana@Example.com"}, headers=admin).json()[
            "code"
        ]
        assert _reg(c, "bob@example.com", code).json()["detail"] == "invalid_invite_code"
        assert _reg(c, "bob@example.com", "AAAA-BBBB-CCCC").status_code == 400
        assert _reg(c, "ana@example.com", code).status_code == 200


def test_a_revoked_invite_stops_working_and_a_used_one_cannot_be_revoked(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch, allow=False)) as c:
        admin = _admin(c)
        first = c.post(f"{API}/admin/registrations/invites", json={}, headers=admin).json()
        assert c.delete(f"{API}/admin/registrations/invites/{first['invite']['id']}", headers=admin).status_code == 204
        assert _reg(c, "late@example.com", first["code"]).status_code == 400

        second = c.post(f"{API}/admin/registrations/invites", json={}, headers=admin).json()
        assert _reg(c, "kept@example.com", second["code"]).status_code == 200
        assert c.delete(f"{API}/admin/registrations/invites/{second['invite']['id']}", headers=admin).status_code == 404


def test_registration_admin_routes_are_admin_only(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch)) as c:
        _admin(c)
        user = {"Authorization": f"Bearer {_reg(c, 'user@example.com').json()['access_token']}"}
        assert c.get(f"{API}/admin/registrations", headers=user).status_code == 403
        assert c.post(f"{API}/admin/registrations/invites", json={}, headers=user).status_code == 403
        assert c.get(f"{API}/admin/registrations").status_code == 401


def test_too_many_refused_or_waiting_registrations_from_one_address_are_refused(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch, approval=True)) as c:
        admin = _admin(c)
        half = REGISTER_ATTEMPTS_PER_ADDRESS // 2
        # Wrong codes and waiting accounts both count.
        wrong = [_reg(c, f"guess{i}@example.com", "AAAA-BBBB-CCCC").status_code for i in range(half)]
        waiting = [_reg(c, f"bot{i}@example.com").status_code for i in range(REGISTER_ATTEMPTS_PER_ADDRESS - half)]
        assert wrong == [400] * half and set(waiting) == {202}
        # Used up: even a valid invite has to wait for the window.
        code = c.post(f"{API}/admin/registrations/invites", json={}, headers=admin).json()["code"]
        limited = _reg(c, "friend@example.com", code)
        assert limited.status_code == 429 and limited.json()["detail"] == "too_many_attempts"


def test_open_registration_is_not_limited_as_before(tmp_path, monkeypatch):
    with TestClient(_app(tmp_path, monkeypatch)) as c:
        answers = {_reg(c, f"user{i}@example.com").status_code for i in range(REGISTER_ATTEMPTS_PER_ADDRESS + 2)}
        assert answers == {200}


def test_a_full_approval_queue_refuses_more_waiting_accounts(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch, approval=True)
    with TestClient(app) as c:
        _admin(c)
        # Lift the per-address limit for this test only: it is the queue cap that is under test.
        app.state.register_attempts._limit = MAX_PENDING_ACCOUNTS + 5
        for i in range(MAX_PENDING_ACCOUNTS):
            assert _reg(c, f"wait{i}@example.com").status_code == 202
        full = _reg(c, "onemore@example.com")
        assert full.status_code == 429 and full.json()["detail"] == "too_many_attempts"
