"""Live resource figures for the admin device page (PAI-DEV-021 live view): a heartbeat's figures are pushed as a
throttled ``device.resources`` event that only the ADMIN stream receives, never a user's stream, never the admin history,
and nothing at all while the owner's sharing switch is off."""

from __future__ import annotations

import threading
import time

import pytest

from pai.api.admin.events import ADMIN_PATTERNS, HISTORY_SKIP, AdminEventStream
from pai.api.routes.task_stream import STREAM_PATTERNS
from pai.config.models.event_bus import EventBusConfig
from pai.devices.resources import DeviceResourceService
from pai.event_bus.bus import EventBus
from pai.event_bus.events import EventType
from pai.notifications.recorder import NotificationRecorder
from pai.orchestration.task_event_publisher import PATTERNS as TASK_EVENT_PATTERNS

API = "/api/v1"
SAMPLE = {"v": 1, "cpu": {"percent": 37, "cores": 8}, "memory": {"total": 1000, "available": 400}}
DEVICE = {
    "name": "Live box",
    "device_type": "desktop",
    "app_version": "1",
    "runtime_version": "1",
    "platform": "linux",
    "platform_version": "6",
    "os_version": "6",
    "architecture": "x86_64",
}


class FakeBus:
    def __init__(self) -> None:
        self.events: list[tuple[EventType, dict]] = []

    async def publish(self, event_type: EventType, data: dict, **_kw: object) -> str:
        self.events.append((event_type, data))
        return "e"


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.mark.asyncio
async def test_service_publishes_latest_throttled_per_device(session_factory):
    bus, clock = FakeBus(), Clock()
    svc = DeviceResourceService(session_factory, clock=clock, event_bus=bus, live_min_interval=10)
    assert await svc.ingest("d1", SAMPLE)
    clock.t += 4
    assert await svc.ingest("d1", SAMPLE)  # stored, but too soon to push again
    assert await svc.ingest("d2", SAMPLE)  # another device has its own budget
    assert [(e, d["device_id"]) for e, d in bus.events] == [
        (EventType.DEVICE_RESOURCES, "d1"),
        (EventType.DEVICE_RESOURCES, "d2"),
    ]
    first = bus.events[0][1]["latest"]
    assert first["cpu"]["percent"] == 37 and first["stale"] is False and "received_at" in first
    clock.t += 10
    await svc.ingest("d1", SAMPLE)
    assert len(bus.events) == 3
    assert await svc.ingest("d1", "garbage") is False  # nothing usable, nothing pushed
    await svc.forget("d1")
    await svc.ingest("d1", SAMPLE)  # forgetting a device resets its budget
    assert len(bus.events) == 4
    await svc.shutdown()


def test_only_the_admin_stream_matches_the_event():
    """User-facing subscribers (session task stream, per-user task log, notification feed) never see it."""
    bus = EventBus(EventBusConfig())
    name = EventType.DEVICE_RESOURCES.value

    def matched(patterns: tuple[str, ...]) -> bool:
        for p in patterns:
            bus._subscriptions[p]["probe"] = object()
        try:
            return bool(bus._get_handlers(name))
        finally:
            bus._subscriptions.clear()

    assert matched(ADMIN_PATTERNS)
    for user_facing in (STREAM_PATTERNS, TASK_EVENT_PATTERNS, NotificationRecorder.PATTERNS):
        assert not matched(tuple(user_facing))
    assert name in HISTORY_SKIP


def _collect(harness, until, timeout: float = 10.0):
    bus = harness.ctx.orchestrator.event_bus
    ready = threading.Event()

    async def collect():
        seen = []
        async with AdminEventStream(bus) as stream:
            ready.set()
            end = time.time() + timeout
            while time.time() < end:
                ev = await stream.next_or_none(0.2)
                if ev is not None:
                    seen.append(ev)
                    if until(seen):
                        break
        return seen

    fut = harness.client.portal.start_task_soon(collect)
    assert ready.wait(5)
    return fut


def test_heartbeat_reaches_admin_stream_not_history_and_respects_the_switch(harness):
    c, owner = harness.client, harness.user["h"]
    dev = c.post(f"{API}/devices/register", headers=owner, json={"device": DEVICE}).json()["device_id"]
    harness.ctx.device_resources._last_live.clear()

    fut = _collect(harness, lambda seen: any(e.event == "device.resources" for e in seen))
    assert c.post(f"{API}/devices/{dev}/heartbeat", headers=owner, json={"resources": SAMPLE}).status_code == 200
    live = [e for e in fut.result(15) if e.event == "device.resources"]
    assert live and live[0].data["device_id"] == dev and live[0].data["latest"]["cpu"]["percent"] == 37
    assert set(live[0].data) == {"device_id", "latest"}  # only the reported figures, nothing about the owner

    # the admin history never keeps them (they repeat every heartbeat; the buckets are the stored record), while the
    # device's other events (registration, status) are kept as before
    time.sleep(0.3)
    hist = harness.get("/events/history", params={"limit": 5000}).json()
    assert hist["enabled"] is True
    kept = {e["event"] for e in hist["events"]}
    assert "device.resources" not in kept and any(k.startswith("device.") for k in kept)

    # the admin stream itself is admin only
    assert c.get(f"{API}/admin/events", headers=owner).status_code in (401, 403)

    # sharing off: the heartbeat brings figures, nothing is published
    sw = f"{API}/devices/{dev}/resource-reporting"
    assert c.put(sw, json={"allow_resource_reporting": False}, headers=owner).status_code == 200
    harness.ctx.device_resources._last_live.clear()
    fut = _collect(harness, lambda seen: any(e.event == "device.resources" for e in seen), timeout=1.5)
    assert c.post(f"{API}/devices/{dev}/heartbeat", headers=owner, json={"resources": SAMPLE}).status_code == 200
    assert not [e for e in fut.result(10) if e.event == "device.resources"]


def test_latest_route_is_admin_only_and_empty_when_sharing_is_off(harness):
    c, owner = harness.client, harness.user["h"]
    dev = c.post(f"{API}/devices/register", headers=owner, json={"device": {**DEVICE, "name": "Poll box"}}).json()[
        "device_id"
    ]
    assert c.post(f"{API}/devices/{dev}/heartbeat", headers=owner, json={"resources": SAMPLE}).status_code == 200
    url = f"{API}/system/devices/{dev}/resources/latest"
    assert c.get(url, headers=owner).status_code == 403
    body = c.get(url, headers=harness.H).json()
    assert body["sharing"] is True and body["latest"]["cpu"]["percent"] == 37 and "points" not in body
    assert c.get(f"{API}/system/devices/nope/resources/latest", headers=harness.H).status_code == 404
    sw = f"{API}/devices/{dev}/resource-reporting"
    assert c.put(sw, json={"allow_resource_reporting": False}, headers=owner).status_code == 200
    assert c.get(url, headers=harness.H).json() == {"device_id": dev, "sharing": False, "latest": None}
