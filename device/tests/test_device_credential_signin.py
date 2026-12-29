"""Device-credential sign-in: enrollment token -> device token, saved, refreshed; no password involved."""

import asyncio
import base64
import json
import time

import httpx
import pytest

from pai_device.config import DeviceConfig
from pai_device.transport import APIClient


def jwt_with_exp(exp: float) -> str:
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    return f"{b64({'alg': 'none'})}.{b64({'exp': exp})}.sig"


def client_with(handler, tmp_path, **kw):
    c = APIClient("http://x/api/v1", token_file=tmp_path / "device_token", **kw)
    c._http = httpx.AsyncClient(base_url="http://x/api/v1", transport=httpx.MockTransport(handler))
    return c


def run(coro):
    return asyncio.run(coro)


def test_enrolls_once_saves_token_and_reports_device_id(tmp_path):
    seen = []
    tok = jwt_with_exp(time.time() + 7 * 86400)

    def handler(req):
        seen.append((req.url.path, json.loads(req.content)))
        return httpx.Response(200, json={"access_token": tok, "user_id": "u1", "device_id": "dev-1"})

    c = client_with(handler, tmp_path, enroll_token="pai_enr_abc")
    assert c.device_mode
    assert run(c.login(retries=1)) == tok
    assert seen == [("/api/v1/devices/enroll", {"enroll_token": "pai_enr_abc"})] or seen[0][0].endswith(
        "/devices/enroll"
    )
    assert c.enrolled_device_id == "dev-1"
    assert (tmp_path / "device_token").read_text() == tok
    assert oct((tmp_path / "device_token").stat().st_mode & 0o777) == "0o600"


def test_restart_refreshes_saved_token_without_the_spent_enrollment_token(tmp_path):
    old, new = jwt_with_exp(time.time() + 3600), jwt_with_exp(time.time() + 7 * 86400)
    (tmp_path / "device_token").write_text(old)
    calls = []

    def handler(req):
        calls.append((req.url.path, req.headers.get("authorization")))
        return httpx.Response(200, json={"access_token": new, "user_id": "u1", "device_id": "dev-1"})

    c = client_with(handler, tmp_path)
    assert run(c.login(retries=1)) == new
    assert calls[0][0].endswith("/devices/token/refresh") and calls[0][1] == f"Bearer {old}"


def test_falls_back_to_enrollment_when_saved_token_is_rejected(tmp_path):
    (tmp_path / "device_token").write_text(jwt_with_exp(time.time() + 3600))
    new = jwt_with_exp(time.time() + 7 * 86400)

    def handler(req):
        if req.url.path.endswith("/token/refresh"):
            return httpx.Response(401, json={"detail": "no"})
        return httpx.Response(200, json={"access_token": new, "user_id": "u", "device_id": "d"})

    assert run(client_with(handler, tmp_path, enroll_token="pai_enr_x").login(retries=1)) == new


def test_no_credential_is_a_clear_error(tmp_path):
    with pytest.raises(RuntimeError, match="PAI_ENROLL_TOKEN"):
        run(client_with(lambda r: httpx.Response(500), tmp_path).login(retries=1))


def test_password_mode_unchanged():
    c = APIClient("http://x/api/v1", "a@b.c", "pw")
    assert not c.device_mode


def test_config_accepts_enroll_token_without_account(monkeypatch, tmp_path):
    for k in ("PAI_SERVER_EMAIL", "PAI_USERNAME", "PAI_SERVER_PASSWORD", "PAI_CONFIG"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PAI_HOME", str(tmp_path))
    monkeypatch.setenv("PAI_BACKEND_URL", "http://x")
    with pytest.raises(RuntimeError, match="account email"):
        DeviceConfig.load()
    monkeypatch.setenv("PAI_ENROLL_TOKEN", "pai_enr_abc")
    cfg = DeviceConfig.load()
    assert cfg.enroll_token == "pai_enr_abc" and cfg.email is None and cfg.password is None


def test_config_restart_with_saved_device_token_needs_no_env_secret(monkeypatch, tmp_path):
    for k in ("PAI_SERVER_EMAIL", "PAI_USERNAME", "PAI_SERVER_PASSWORD", "PAI_ENROLL_TOKEN", "PAI_CONFIG"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PAI_HOME", str(tmp_path))
    monkeypatch.setenv("PAI_BACKEND_URL", "http://x")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "device_token").write_text("t")
    assert DeviceConfig.load().email is None


@pytest.fixture
def with_password(monkeypatch, tmp_path):
    """A device set up with an e-mail and password, as before two-step verification."""
    for name, value in {
        "PAI_BACKEND_URL": "http://x",
        "PAI_SERVER_EMAIL": "me@example.com",
        "PAI_SERVER_PASSWORD": "secret",
        "PAI_HOME": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("PAI_ENROLL_TOKEN", raising=False)
    monkeypatch.delenv("PAI_STATE_DIR", raising=False)
    (tmp_path / "state").mkdir()
    return tmp_path / "state" / "device_token"


def test_a_sign_in_code_wins_over_a_password(with_password, monkeypatch):
    assert DeviceConfig.load().password == "secret"
    monkeypatch.setenv("PAI_ENROLL_TOKEN", "pai_enr_abc")
    cfg = DeviceConfig.load()
    assert cfg.enroll_token == "pai_enr_abc" and cfg.email is None and cfg.password is None


def test_after_enrolling_the_saved_credential_is_used_until_it_expires(with_password):
    with_password.write_text(jwt_with_exp(time.time() + 3600))
    assert DeviceConfig.load().password is None
    with_password.write_text(jwt_with_exp(time.time() - 5))
    assert DeviceConfig.load().password == "secret"
