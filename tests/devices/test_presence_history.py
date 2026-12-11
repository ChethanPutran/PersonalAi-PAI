"""Device presence history: transitions are recorded once, intervals/uptime are derived correctly,
and the admin endpoints expose them."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pai.devices.presence_history import bucketize, build_intervals, summarize
from pai.storage.models import UserModel
from pai.storage.repositories.device import DeviceRepository

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config  # noqa: E402
from pai.server.factory import create_application  # noqa: E402

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def h(n):
    return T0 + timedelta(hours=n)


# ---------------- pure maths ----------------

def test_intervals_and_summary():
    ev = [(h(1), "online"), (h(3), "offline"), (h(4), "online")]
    iv = build_intervals(ev, "offline", T0, h(6))
    assert [(i.status, i.seconds / 3600) for i in iv] == [
        ("offline", 1), ("online", 2), ("offline", 1), ("online", 2)]
    s = summarize(iv, ev)
    assert s["online_seconds"] == 4 * 3600 and s["uptime_pct"] == pytest.approx(66.67)
    assert s["connections"] == 2 and s["disconnections"] == 1 and s["longest_online_seconds"] == 2 * 3600


def test_nothing_recorded_before_first_event_is_not_guessed():
    iv = build_intervals([(h(2), "online")], None, T0, h(4))
    assert len(iv) == 1 and iv[0].start == h(2)
    assert summarize(iv, [(h(2), "online")])["uptime_pct"] == 100.0
    assert summarize([], [])["uptime_pct"] is None


def test_buckets_split_online_time():
    iv = build_intervals([(h(0) + timedelta(minutes=30), "online")], "offline", T0, h(2))
    b = bucketize(iv, T0, h(2), 3600)
    assert [x["online_seconds"] for x in b] == [1800, 3600]


# ---------------- repository ----------------

async def _device(session_factory, did="d1"):
    async with session_factory() as s:
        s.add(UserModel(id="u1", email="a@b.c", hashed_password="x"))
        await s.commit()
    async with session_factory() as s:
        await DeviceRepository(s).upsert(did, name="Laptop", user_id="u1", status="offline")
        await s.commit()


@pytest.mark.asyncio
async def test_only_real_transitions_are_recorded(session_factory):
    await _device(session_factory)
    async with session_factory() as s:
        repo = DeviceRepository(s)
        await repo.update_status("d1", "online")
        await repo.update_status("d1", "online")          # no change: no event
        await repo.update_status("d1", "offline", "heartbeat_timeout")
        await s.commit()
    async with session_factory() as s:
        ev = await DeviceRepository(s).presence_events("d1")
    assert [(e.status, e.reason) for e in ev] == [
        ("offline", "registered"), ("online", "connected"), ("offline", "heartbeat_timeout")]


@pytest.mark.asyncio
async def test_restart_marks_stale_online_devices_offline_with_an_event(session_factory):
    await _device(session_factory)
    async with session_factory() as s:
        repo = DeviceRepository(s)
        await repo.update_status("d1", "online")
        assert await repo.mark_offline_except([]) == 1
        await s.commit()
    async with session_factory() as s:
        last = (await DeviceRepository(s).presence_events("d1"))[-1]
    assert (last.status, last.reason) == ("offline", "backend_restart")


@pytest.mark.asyncio
async def test_deleting_a_device_removes_its_history(session_factory):
    await _device(session_factory)
    async with session_factory() as s:
        repo = DeviceRepository(s)
        await repo.update_status("d1", "online")
        await repo.delete("d1")
        await s.commit()
    async with session_factory() as s:
        assert await DeviceRepository(s).presence_events("d1") == []


# ---------------- HTTP ----------------

API = "/api/v1"


def test_admin_endpoints(tmp_path):
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:
        r = client.post(f"{API}/auth/register", json={"email": "admin@example.com", "password": "correct-horse-1"})
        admin = {"Authorization": "Bearer " + r.json()["access_token"]}
        bob = {"Authorization": "Bearer " + client.post(
            f"{API}/auth/register", json={"email": "bob@example.com", "password": "correct-horse-1"}).json()["access_token"]}
        assert client.get(f"{API}/system/devices/nope/history", headers=admin).status_code == 404
        assert client.get(f"{API}/system/devices/nope/history", headers=bob).status_code == 403

        dm = app.state.context.orchestrator.device_manager
        uid = client.get(f"{API}/account/profile", headers=admin).json()["id"]

        import asyncio
        async def seed():
            async with dm._session_factory() as s:
                await DeviceRepository(s).upsert("dev-1", name="Box", user_id=uid, status="offline", hostname="box")
                await s.commit()
            async with dm._session_factory() as s:
                await DeviceRepository(s).update_status("dev-1", "online")
                await s.commit()
        client.portal.call(seed) if hasattr(client, "portal") and client.portal else asyncio.run(seed())

        d = client.get(f"{API}/system/devices/dev-1", headers=admin).json()
        assert d["owner"]["email"] == "admin@example.com" and d["switches"]["terminal"] is False

        bad = client.get(f"{API}/system/devices/dev-1/history?range=2y", headers=admin)
        assert bad.status_code == 422
        hist = client.get(f"{API}/system/devices/dev-1/history?range=24h", headers=admin).json()
        assert hist["events"][0]["status"] == "online"
        assert hist["summary"]["connections"] == 1 and hist["bucket"] == "hour" and len(hist["buckets"]) in (24, 25)


# ---------------- retention ----------------

async def _seed_events(session_factory, rows):
    from pai.storage.models import DevicePresenceEventModel
    async with session_factory() as s:
        for did, status, at in rows:
            s.add(DevicePresenceEventModel(device_id=did, status=status, reason="t", at=at))
        await s.commit()


@pytest.mark.asyncio
async def test_prune_keeps_recent_events_and_one_anchor_per_device(session_factory):
    await _device(session_factory)
    async with session_factory() as s:
        await DeviceRepository(s).upsert("d2", name="Phone", user_id="u1", status="offline")
        await s.commit()
    now = datetime.now(timezone.utc)
    old = lambda d: now - timedelta(days=d)  # noqa: E731
    await _seed_events(session_factory, [
        ("d1", "online", old(200)), ("d1", "offline", old(150)), ("d1", "online", old(120)),   # 3 old: keep newest
        ("d1", "offline", old(5)),                                                              # recent: untouched
        ("d2", "online", old(300)),                                                             # only old one: anchor
    ])
    cutoff = now - timedelta(days=90)
    async with session_factory() as s:
        removed = await DeviceRepository(s).prune_presence_events(cutoff)
        await s.commit()
    # the "registered" rows written by upsert are recent, so they stay too
    assert removed == 2
    async with session_factory() as s:
        repo = DeviceRepository(s)
        d1 = [e.status for e in await repo.presence_events("d1")]
        d2 = [e.status for e in await repo.presence_events("d2")]
    assert len(d1) == 3            # registered + anchor (online, 120d) + recent offline
    assert "online" in d2          # d2's only old event is its anchor


@pytest.mark.asyncio
async def test_prune_with_nothing_old_deletes_nothing(session_factory):
    await _device(session_factory)
    async with session_factory() as s:
        n = await DeviceRepository(s).prune_presence_events(datetime.now(timezone.utc) - timedelta(days=90))
    assert n == 0


@pytest.mark.asyncio
async def test_manager_prune_uses_the_configured_retention(session_factory):
    from types import SimpleNamespace
    from pai.devices.manager import DeviceManager
    await _device(session_factory)
    now = datetime.now(timezone.utc)
    await _seed_events(session_factory, [
        ("d1", "online", now - timedelta(days=40)), ("d1", "offline", now - timedelta(days=35)),
        ("d1", "online", now - timedelta(days=2))])
    mgr = DeviceManager.__new__(DeviceManager)
    mgr._config = SimpleNamespace(presence_retention_days=30)
    mgr._sessions = SimpleNamespace(session=session_factory)
    assert mgr.presence_retention_days == 30
    removed = await mgr.prune_presence()
    assert removed == 1            # 40d event dropped, 35d kept as anchor
