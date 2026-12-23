"""ISS-0433: the public auth endpoints must not say which e-mail addresses have an account.

- With registration closed, ``/auth/register`` answers the same 403 for a registered and an unknown e-mail (the
  e-mail lookup used to run first and answer 409 for a registered one).
- ``/auth/login`` with an unknown e-mail runs the same bcrypt check as a wrong password (against a dummy hash) and
  answers the same 401, so neither the body nor the timing tells them apart.
"""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.api.routes import auth as auth_routes
from pai.server.factory import create_application

API = "/api/v1"
PASSWORD = "correct-horse-1"


def _reg(c: TestClient, email: str):
    return c.post(f"{API}/auth/register", json={"email": email, "password": PASSWORD})


def _login(c: TestClient, email: str, password: str):
    return c.post(f"{API}/auth/login", json={"email": email, "password": password})


def test_closed_registration_answers_the_same_for_known_and_unknown_emails(tmp_path, monkeypatch):
    cfg = isolated_config(tmp_path)
    monkeypatch.setattr(cfg.security.authentication, "allow_registration", False)
    with TestClient(create_application(cfg)) as c:
        first = _reg(c, "boss@example.com")  # the bootstrap account is still allowed
        assert first.status_code in (200, 201) and first.json()["is_admin"] is True
        known = _reg(c, "boss@example.com")
        unknown = _reg(c, "nobody@example.com")
        assert known.status_code == unknown.status_code == 403
        assert known.json() == unknown.json()


def test_open_registration_still_refuses_a_duplicate(tmp_path):
    with TestClient(create_application(isolated_config(tmp_path))) as c:
        assert _reg(c, "boss@example.com").status_code in (200, 201)
        assert _reg(c, "boss@example.com").status_code == 409


@pytest.fixture
def verify_calls(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Record every hash ``averify_password`` is asked to check, from the login route."""
    calls: list[str | None] = []
    real = auth_routes.averify_password

    async def spy(plain: str, hashed: str | None) -> bool:
        calls.append(hashed)
        return await real(plain, hashed)

    monkeypatch.setattr(auth_routes, "averify_password", spy)
    return calls


def test_unknown_email_login_runs_bcrypt_and_answers_like_a_wrong_password(tmp_path, verify_calls):
    with TestClient(create_application(isolated_config(tmp_path))) as c:
        assert _reg(c, "boss@example.com").status_code in (200, 201)

        wrong = _login(c, "boss@example.com", "not-the-password")
        assert len(verify_calls) == 1
        unknown = _login(c, "nobody@example.com", "not-the-password")
        assert len(verify_calls) == 2, "an unknown e-mail must still run the password check"
        assert verify_calls[1] and verify_calls[1].startswith("$2"), "checked against a real bcrypt hash"

        assert wrong.status_code == unknown.status_code == 401
        assert wrong.json() == unknown.json()

        # the dummy hash is made once and reused
        _login(c, "nobody2@example.com", "x-password")
        assert verify_calls[2] == verify_calls[1]
