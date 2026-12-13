"""Device resource reporting: validation, bucket averaging, retention, the owner switch and the admin endpoints."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pai.devices.resources import DeviceResourceService, merge_rows, sanitize_profile, sanitize_sample
from pai.storage.models import UserModel
from pai.storage.repositories.device import DeviceRepository

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application

GOOD = {
    "v": 1,
    "cpu": {"percent": 40, "cores": 8},
    "memory": {"total": 1000, "available": 250},
    "disk": {"total": 100, "free": 40},
    "gpus": [{"name": "A", "util": 50, "mem_total": 100, "mem_used": 25}],
    "network": {"kind": "wifi", "rx_bps": 10, "tx_bps": 5},
    "battery": {"percent": 80, "charging": False},
    "pai": {"cpu_percent": 2, "rss": 5, "tasks_running": 1},
}


# ---------------- validation ----------------


def test_sanitize_derives_and_clamps():
    s = sanitize_sample(GOOD)
    assert s["memory"]["used_pct"] == 75.0 and s["disk"]["used_pct"] == 60.0
    assert s["gpus"][0]["mem_used_pct"] == 25.0 and s["battery"]["percent"] == 80


def test_sanitize_never_invents_or_trusts():
    bad = sanitize_sample(
        {
            "cpu": {"percent": 900},
            "memory": {"total": "x", "available": float("nan")},
            "battery": {"percent": 140},
            "network": {"kind": "satellite", "rx_bps": -5},
            "thermal": "lava",
            "gpus": "no",
        }
    )
    assert bad["cpu"]["percent"] is None and bad["memory"]["used_pct"] is None
    assert bad["battery"] is None and bad["network"]["kind"] == "unknown" and bad["network"]["rx_bps"] is None
    assert bad["thermal"] is None and bad["gpus"] == []
    assert sanitize_sample("nope") is None and sanitize_sample({"v": 2}) is None


def test_profile_and_gpu_cap():
    assert sanitize_profile(5) is None
    p = sanitize_profile({"cpu_model": " X " * 100, "cores": 8, "gpus": [{"name": "g"}] * 50, "has_battery": "yes"})
    assert len(p["gpus"]) == 16 and p["has_battery"] is None and len(p["cpu_model"]) <= 120


def test_merge_rows_is_sample_weighted():
    a = {"samples": 1, "cpu_avg": 10.0, "cpu_max": 10.0, "battery_min": 50.0, "battery_last": 50.0}
    b = {"samples": 3, "cpu_avg": 20.0, "cpu_max": 30.0, "battery_min": 40.0, "battery_last": 40.0}
    m = merge_rows(a, b)
    assert m["samples"] == 4 and m["cpu_avg"] == 17.5 and m["cpu_max"] == 30.0 and m["battery_min"] == 40.0


# ---------------- service ----------------


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 1, 12, 0, 1, tzinfo=UTC).timestamp()

    def __call__(self):
        return self.t


async def _device(session_factory, did="d1"):
    async with session_factory() as s:
        s.add(UserModel(id="u1", email="a@b.c", hashed_password="x"))
        await s.commit()
    async with session_factory() as s:
        await DeviceRepository(s).upsert(did, name="Laptop", user_id="u1", status="online")
        await s.commit()


@pytest.mark.asyncio
async def test_buckets_average_flush_and_prune(session_factory):
    await _device(session_factory)
    clock = Clock()
    svc = DeviceResourceService(session_factory, bucket_seconds=300, retention_days=10, clock=clock)
    for cpu in (10, 30):
        await svc.ingest("d1", {**GOOD, "cpu": {"percent": cpu}})
        clock.t += 20
    assert svc.latest("d1")["cpu"]["percent"] == 30 and svc.latest("d1")["stale"] is False
    start = datetime.fromtimestamp(clock.t - 40 - 1, tz=UTC)
    live = await svc.history("d1", start - timedelta(hours=1), start + timedelta(hours=1))
    assert (
        live[0]["cpu_avg"] == 20 and live[0]["cpu_max"] == 30 and live[0]["samples"] == 2
    )  # the open bucket is visible
    clock.t += 600  # next bucket
    assert svc.latest("d1")["stale"] is True
    await svc.flush_due()
    rows = await svc.history("d1", start - timedelta(hours=1), start + timedelta(hours=1))
    assert len(rows) == 1 and rows[0]["cpu_avg"] == 20

    clock.t += 11 * 86400  # older than the retention
    assert await svc.prune() == 1
    assert await svc.history("d1", start - timedelta(days=30), start + timedelta(days=30)) == []


@pytest.mark.asyncio
async def test_restart_mid_bucket_merges_instead_of_failing(session_factory):
    await _device(session_factory)
    clock = Clock()
    a = DeviceResourceService(session_factory, clock=clock)
    await a.ingest("d1", GOOD)
    await a.shutdown()  # flushes the partial bucket
    clock.t += 20
    b = DeviceResourceService(session_factory, clock=clock)
    await b.ingest("d1", {**GOOD, "cpu": {"percent": 80}})
    await b.shutdown()
    rows = await DeviceResourceService(session_factory, clock=clock).history(
        "d1", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)
    )
    assert len(rows) == 1 and rows[0]["samples"] == 2 and rows[0]["cpu_max"] == 80


@pytest.mark.asyncio
async def test_forget_deletes_stored_and_unusable_sample_is_ignored(session_factory):
    await _device(session_factory)
    svc = DeviceResourceService(session_factory, clock=Clock())
    assert await svc.ingest("d1", "garbage") is False
    await svc.ingest("d1", GOOD, {"cores": 8, "cpu_model": "X"})
    await svc.flush_all()
    await svc.forget("d1", delete_stored=True)
    assert svc.latest("d1") is None
    async with session_factory() as s:
        assert (await DeviceRepository(s).get("d1")).resource_profile is None
    assert await svc.history("d1", datetime(2020, 1, 1, tzinfo=UTC), datetime(2030, 1, 1, tzinfo=UTC)) == []


# ---------------- HTTP ----------------

API = "/api/v1"


def _reg(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def test_heartbeat_switch_and_admin_endpoints(tmp_path):
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:
        admin, bob = _reg(client, "admin@example.com"), _reg(client, "bob@example.com")
        dev = client.post(
            f"{API}/devices/register",
            headers=admin,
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

        def hb(body):
            return client.post(f"{API}/devices/{dev}/heartbeat", json=body, headers=admin)

        assert hb({"resources": GOOD, "profile": {"cores": 8, "cpu_model": "X"}}).status_code == 200
        d = client.get(f"{API}/system/devices/{dev}", headers=admin).json()
        assert d["resources"]["cpu"]["percent"] == 40 and d["switches"]["resource_reporting"] is True
        assert d["resource_profile"]["cores"] == 8
        r = client.get(f"{API}/system/devices/{dev}/resources?range=1h", headers=admin).json()
        assert r["sharing"] is True and r["retention_days"] == 10 and len(r["points"]) == 1
        assert client.get(f"{API}/system/devices/{dev}/resources?range=3y", headers=admin).status_code == 422
        assert client.get(f"{API}/system/devices/{dev}/resources", headers=bob).status_code == 403

        # the owner's switch: someone else cannot touch it; off = nothing kept, new figures ignored
        sw = f"{API}/devices/{dev}/resource-reporting"
        assert client.get(sw, headers=admin).json()["allow_resource_reporting"] is True
        assert client.put(sw, json={"allow_resource_reporting": False}, headers=bob).status_code == 404
        assert client.put(sw, json={"allow_resource_reporting": "maybe"}, headers=admin).status_code == 422
        assert (
            client.put(sw, json={"allow_resource_reporting": False}, headers=admin).json()["allow_resource_reporting"]
            is False
        )
        assert hb({"resources": GOOD}).status_code == 200
        d = client.get(f"{API}/system/devices/{dev}", headers=admin).json()
        assert d["resources"] is None and d["resource_profile"] is None
        assert (
            client.get(f"{API}/account/devices", headers=admin).json()["devices"][0]["allow_resource_reporting"]
            is False
        )
