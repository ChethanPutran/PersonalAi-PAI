"""Regression tests: access-log token redaction (ISS-0097), reconcile ownership (ISS-0031),
anonymous websockets removed (ISS-0106), source-device claim must be owned (ISS-0189)."""

import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.observability.access_redact import install_access_log_redaction
from pai.server.factory import create_application

API = "/api/v1"
DEVICE = {
    "name": "Laptop",
    "device_type": "desktop",
    "app_version": "1.0.0",
    "runtime_version": "1.0.0",
    "platform": "linux",
    "platform_version": "6",
    "os_version": "6.1",
    "architecture": "x86_64",
}


def test_access_log_redacts_token_and_ticket():
    install_access_log_redaction()
    install_access_log_redaction()  # idempotent
    log = logging.getLogger("uvicorn.access")
    seen = []

    class H(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    h = H()
    log.addHandler(h)
    old = log.level
    log.setLevel(logging.INFO)
    try:
        log.info('%s - "%s %s HTTP/%s" %d', "1.2.3.4:5", "GET", "/ws?token=eyJSECRET&x=1&ticket=abc", "1.1", 101)
    finally:
        log.removeHandler(h)
        log.setLevel(old)
    assert "eyJSECRET" not in seen[0] and "abc" not in seen[0]
    assert "token=[REDACTED]" in seen[0] and "x=1" in seen[0]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("iss")))
    with TestClient(app) as client:

        def signup(email):
            r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
            assert r.status_code in (200, 201), r.text
            return {"Authorization": "Bearer " + r.json()["access_token"]}

        alice, mallory = signup("a@example.com"), signup("m@example.com")
        r = client.post(f"{API}/devices/register", json={"device": DEVICE}, headers=alice)
        assert r.status_code == 200, r.text
        yield client, alice, mallory, r.json()["device_id"]


def test_reconcile_requires_ownership(world):
    client, alice, mallory, dev = world
    body = {"plugins": []}
    assert client.post(f"{API}/plugins/device/{dev}/reconcile", json=body, headers=mallory).status_code == 404
    assert client.post(f"{API}/plugins/device/nope/reconcile", json=body, headers=alice).status_code == 404
    assert client.post(f"{API}/plugins/device/{dev}/reconcile", json=body).status_code in (401, 403)


def test_anonymous_translate_and_permission_websockets_are_gone(world):
    client, *_ = world
    for path in ("/ws/translate", "/ws/permissions"):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(f"{API}/devices{path}"):
                pass


def test_foreign_or_unknown_source_device_does_not_bypass_remote_switch(world):
    client, alice, mallory, dev = world
    url = f"{API}/plugins/camera_linux/install"
    # mallory claims alice's device as her source: not hers, so she just gets "not found"
    assert client.post(url, json={"device_id": dev}, headers={**mallory, "X-PAI-Device-Id": dev}).status_code == 404
    # alice claims an id that is not a device of hers: treated as remote, so the switch (off) denies
    r = client.post(url, json={"device_id": dev}, headers={**alice, "X-PAI-Device-Id": "made-up"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "remote_install_disabled"


def test_chat_rejects_foreign_device_id(world):
    client, _alice, mallory, dev = world
    r = client.post(f"{API}/chat", json={"device_id": dev, "message": "hi"}, headers=mallory)
    assert r.status_code == 404
