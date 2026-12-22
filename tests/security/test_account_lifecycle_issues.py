"""ISS-0098: the registration switch (open by default, the first account always allowed)."""

import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application

API = "/api/v1"


def _reg(c: TestClient, email: str):
    return c.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})


def test_registration_switch_closes_open_signup_but_not_the_first_account(tmp_path, monkeypatch):
    cfg = isolated_config(tmp_path)
    # monkeypatch: load_config may hand back a shared object, the switch must not leak into other tests
    monkeypatch.setattr(cfg.security.authentication, "allow_registration", False)
    with TestClient(create_application(cfg)) as c:
        first = _reg(c, "boss@example.com")
        assert first.status_code in (200, 201) and first.json()["is_admin"] is True
        assert _reg(c, "other@example.com").status_code == 403


def test_registration_is_open_by_default(tmp_path):
    with TestClient(create_application(isolated_config(tmp_path))) as c:
        assert _reg(c, "boss@example.com").status_code in (200, 201)
        assert _reg(c, "other@example.com").status_code in (200, 201)
