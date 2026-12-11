"""E-mail addresses are one account whatever their case (ISS-0188 / ISS-0098)."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402

from pai.server.factory import create_application  # noqa: E402

API = "/api/v1"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_ADMIN_EMAILS", "boss@example.com")
    with TestClient(create_application(isolated_config(tmp_path))) as c:
        yield c


def reg(c, email):
    return c.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})


def test_case_variant_cannot_register_twice_and_login_ignores_case(client):
    first = reg(client, "first@example.com")  # first user is admin; keeps the next ones plain
    assert first.status_code in (200, 201)
    r = reg(client, "Alice@Example.com")
    assert r.status_code in (200, 201) and r.json()["email"] == "alice@example.com"
    assert reg(client, "alice@example.COM").status_code == 409
    assert reg(client, " alice@example.com ").status_code == 409
    login = client.post(f"{API}/auth/login", json={"email": "ALICE@example.com", "password": "correct-horse-1"})
    assert login.status_code == 200 and login.json()["user_id"] == r.json()["user_id"]


def test_admin_email_list_matches_the_normalised_address(client):
    reg(client, "first@example.com")
    r = reg(client, "Boss@Example.com")
    assert r.status_code in (200, 201) and r.json()["is_admin"] is True
    assert r.json()["email"] == "boss@example.com"
