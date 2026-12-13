"""The owner-readable resource summary: pure function and the REST route (owner only, switch honoured)."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from pai.devices.resource_summary import ResourceState, summarize_resources
from pai.devices.resources import sanitize_sample

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application

API = "/api/v1"
GOOD = {
    "v": 1,
    "cpu": {"percent": 40, "cores": 8},
    "memory": {"total": 1000, "available": 250},
    "disk": {"total": 100, "free": 40},
    "network": {"kind": "wifi", "rx_bps": 10, "tx_bps": 5},
    "battery": {"percent": 80, "charging": False},
}


def _latest(stale: bool) -> dict:
    sample = sanitize_sample(GOOD)
    assert sample is not None
    return {**sample, "age_seconds": 12.0, "stale": stale}


def test_switch_off_says_off_and_shows_no_figures() -> None:
    out = summarize_resources("d1", False, _latest(False))
    assert out.state is ResourceState.OFF and out.cpu_percent is None and out.sharing is False


def test_no_sample_yet_is_unavailable_not_zero() -> None:
    out = summarize_resources("d1", True, None)
    assert out.state is ResourceState.UNAVAILABLE and out.cpu_percent is None


def test_live_and_stale_carry_the_figures() -> None:
    live = summarize_resources("d1", True, _latest(False))
    assert live.state is ResourceState.LIVE
    assert (live.cpu_percent, live.memory_used_pct, live.disk_used_pct) == (40, 75, 60)
    assert (live.battery_percent, live.charging, live.network_kind) == (80, False, "wifi")
    assert summarize_resources("d1", True, _latest(True)).state is ResourceState.STALE


def test_missing_figures_stay_none() -> None:
    sample = sanitize_sample({"v": 1, "cpu": {"percent": 10}})
    assert sample is not None
    out = summarize_resources("d1", True, {**sample, "age_seconds": 1.0, "stale": False})
    assert out.battery_percent is None and out.disk_used_pct is None


def _reg(client: TestClient, email: str) -> dict[str, str]:
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_route_is_owner_only_and_follows_the_switch(tmp_path: Path) -> None:
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:
        owner, other = _reg(client, "owner@example.com"), _reg(client, "other@example.com")
        dev = client.post(
            f"{API}/devices/register",
            headers=owner,
            json={
                "device": {
                    "name": "Box",
                    "device_type": "desktop",
                    "app_version": "1",
                    "runtime_version": "1",
                    "platform": "linux",
                    "platform_version": "6",
                    "os_version": "6",
                    "architecture": "x86_64",
                }
            },
        ).json()["device_id"]
        url = f"{API}/devices/{dev}/resources/latest"
        assert client.get(url, headers=owner).json()["state"] == "unavailable"
        assert client.post(f"{API}/devices/{dev}/heartbeat", json={"resources": GOOD}, headers=owner).status_code == 200
        body = client.get(url, headers=owner).json()
        assert body["state"] == "live" and body["cpu_percent"] == 40 and body["memory_used_pct"] == 75
        assert client.get(url, headers=other).status_code == 404  # someone else's device is "not found"
        assert client.get(url).status_code in (401, 403)
        client.put(f"{API}/devices/{dev}/resource-reporting", json={"allow_resource_reporting": False}, headers=owner)
        off = client.get(url, headers=owner).json()
        assert off["state"] == "off" and off["cpu_percent"] is None
