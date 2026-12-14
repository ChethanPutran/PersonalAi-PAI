"""`api.cors.enabled` is honoured (ISS-0099) and /system/status is for admins only (ISS-0093)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application

ORIGIN = "http://localhost:3000"
PREFLIGHT = {"Origin": ORIGIN, "Access-Control-Request-Method": "GET"}


def _signup(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/api/v1/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory):
    with TestClient(create_application(isolated_config(tmp_path_factory.mktemp("cors_on")))) as c:
        yield c


def test_cors_headers_are_sent_when_enabled(client: TestClient) -> None:
    r = client.options("/api/v1/system/health", headers=PREFLIGHT)
    assert r.headers.get("access-control-allow-origin") == ORIGIN


def test_no_cors_headers_when_switched_off(tmp_path: Path) -> None:
    config = isolated_config(tmp_path)
    config.api.cors.enabled = False
    with TestClient(create_application(config)) as c:
        r = c.options("/api/v1/system/health", headers=PREFLIGHT)
        assert "access-control-allow-origin" not in r.headers


def test_status_needs_an_admin(client: TestClient) -> None:
    admin = _signup(client, "root@example.com")  # the first account is the admin
    user = _signup(client, "dave@example.com")
    assert client.get("/api/v1/system/status", headers=user).status_code == 403
    assert client.get("/api/v1/system/status", headers=admin).status_code == 200
