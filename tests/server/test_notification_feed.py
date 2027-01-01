"""The notification feed (PAI-COM-011): what the recorder turns events into, retention, read state, push frames,
and the owner-only routes on the real app."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from pai.config.models.notification_feed import NotificationFeedConfig
from pai.notifications.feed import (
    PUSH_FRAME_TYPE,
    NewNotification,
    NotificationFeed,
    NotificationKind,
    NotificationLevel,
    SubjectType,
)
from pai.notifications.recorder import NotificationRecorder, RecordingNotifier
from pai.server.factory import create_application
from pai_bus import Event

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

API = "/api/v1"


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def tick(self, **kw: float) -> None:
        self.now += timedelta(**kw)


class _Devices:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.connected = {"d1"}

    async def list_devices(self, user_id: str) -> list[Any]:
        return [SimpleNamespace(id="d1", name="Desk Linux"), SimpleNamespace(id="d2", name="Pixel 8")]

    async def is_connected(self, device_id: str) -> bool:
        return device_id in self.connected

    async def send(self, device_id: str, message: dict[str, Any]) -> None:
        self.sent.append((device_id, message))


class _Bus:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    async def subscribe(self, event_type: Any, handler: Any) -> str:
        self.handlers[str(event_type)] = handler
        return str(event_type)

    async def unsubscribe(self, subscription_id: str) -> bool:
        return self.handlers.pop(subscription_id, None) is not None

    async def emit(self, name: str, data: dict[str, Any]) -> None:
        await self.handlers[name](Event(event_type=name, data=data))


def _feed(session_factory: Any, clock: _Clock, devices: _Devices | None = None, **cfg: Any) -> NotificationFeed:
    return NotificationFeed(
        session_factory=session_factory, config=NotificationFeedConfig(**cfg), devices=devices, clock=clock
    )


def _route(uid: str, rid: str) -> dict[str, Any]:
    return {"user_id": uid, "request_id": rid, "session_id": "s"}


@pytest.mark.asyncio
async def test_an_acting_request_is_recorded_once_and_a_chat_answer_is_not(session_factory: Any) -> None:
    clock, devices = _Clock(), _Devices()
    feed = _feed(session_factory, clock, devices)
    bus = _Bus()
    rec = NotificationRecorder(event_bus=bus, feed=feed, devices=devices)
    await rec.start()

    # a chat-only answer: nothing
    await bus.emit(
        "dag.started", {**_route("u1", "r0"), "steps": [{"task_id": "t", "capability": "chat.reply", "title": "Reply"}]}
    )
    await bus.emit("dag.completed", {**_route("u1", "r0"), "status": "completed"})
    assert (await feed.page("u1")).items == []

    # an acting request in two stages: one line, updated
    steps = [{"task_id": "s1", "capability": "files.list", "title": "List the logs"}]
    await bus.emit("dag.started", {**_route("u1", "r1"), "steps": steps})
    await bus.emit(
        "dag.task_finished", {**_route("u1", "r1"), "task_id": "T1", "capability": "files.list", "status": "completed"}
    )
    await bus.emit(  # a step the plan's script did not come to is neither done nor failed
        "dag.task_finished", {**_route("u1", "r1"), "task_id": "T0", "capability": "files.read", "status": "not_needed"}
    )
    await bus.emit("dag.completed", {**_route("u1", "r1"), "status": "completed"})
    await bus.emit(
        "dag.task_finished", {**_route("u1", "r1"), "task_id": "T2", "capability": "files.read", "status": "failed"}
    )
    await bus.emit("dag.failed", {**_route("u1", "r1"), "status": "failed"})

    page = await feed.page("u1")
    assert len(page.items) == 1 and page.unread == 1
    item = page.items[0]
    assert item.kind is NotificationKind.REQUEST_FAILED and item.level is NotificationLevel.ERROR
    assert item.title == "List the logs" and item.request_id == "r1" and item.task_id == "T1"
    assert "1 of 2 steps" in item.body
    assert (await feed.page("u2")).items == [], "per user"
    # every entry was pushed to the owner's connected device only
    assert [d for d, _ in devices.sent] == ["d1", "d1"] and devices.sent[0][1]["type"] == PUSH_FRAME_TYPE
    await rec.stop()
    assert bus.handlers == {}


@pytest.mark.asyncio
async def test_a_scheduled_script_is_no_request(session_factory: Any) -> None:
    """The scheduler says how its runs ended, and only when there is something to say."""
    feed, bus = _feed(session_factory, _Clock()), _Bus()
    rec = NotificationRecorder(event_bus=bus, feed=feed, devices=_Devices())
    await rec.start()
    run = _route("u1", "schedule:7:2027-01-04T07:00:00")
    steps = [{"task_id": "c1", "capability": "files.list", "title": "List the logs"}]
    await bus.emit("dag.started", {**run, "steps": steps})
    await bus.emit("dag.task_finished", {**run, "task_id": "T1", "capability": "files.list", "status": "failed"})
    await bus.emit("dag.failed", {**run, "status": "failed"})
    assert (await feed.page("u1")).items == []
    await rec.stop()


@pytest.mark.asyncio
async def test_an_approval_is_recorded_and_read_once_answered(session_factory: Any) -> None:
    feed, bus = _feed(session_factory, _Clock()), _Bus()
    rec = NotificationRecorder(event_bus=bus, feed=feed)
    await rec.start()
    await bus.emit(
        "task.confirmation_requested",
        {"user_id": "u1", "task_id": "T9", "title": "Delete 4 old backups", "capability": "files.delete"},
    )
    item = (await feed.page("u1")).items[0]
    assert item.kind is NotificationKind.APPROVAL_NEEDED and item.level is NotificationLevel.ATTENTION
    assert item.title == "Delete 4 old backups needs your approval" and item.subject_type is SubjectType.TASK
    assert item.subject_id == "T9" and not item.read
    await bus.emit("task.confirmation_resolved", {"user_id": "u1", "task_id": "T9", "outcome": "approved"})
    assert (await feed.page("u1")).items[0].read
    await bus.emit("task.confirmation_requested", {"task_id": "T10"})  # no owner: dropped
    # another round of the same loop, asked at the same time: one entry is enough
    await bus.emit("task.confirmation_requested", {"user_id": "u1", "task_id": "T11", "further_round": True})
    assert len((await feed.page("u1")).items) == 1
    await rec.stop()


@pytest.mark.asyncio
async def test_a_device_blip_says_nothing_and_a_real_outage_is_recorded_then_cleared(session_factory: Any) -> None:
    devices = _Devices()
    feed, bus = _feed(session_factory, _Clock()), _Bus()
    rec = NotificationRecorder(event_bus=bus, feed=feed, devices=devices, offline_grace_seconds=0.05)
    await rec.start()
    await bus.emit("device.disconnected", {"device_id": "d2", "user_id": "u1"})
    await bus.emit("device.connected", {"device_id": "d2", "user_id": "u1"})
    await asyncio.sleep(0.1)
    assert (await feed.page("u1")).items == []

    await bus.emit("device.disconnected", {"device_id": "d2", "user_id": "u1"})
    await asyncio.sleep(0.1)
    await bus.emit("device.connected", {"device_id": "d2", "user_id": "u1"})
    titles = [i.title for i in (await feed.page("u1")).items]
    assert titles == ["Pixel 8 is back online", "Pixel 8 went offline"]
    await rec.stop()


@pytest.mark.asyncio
async def test_failed_plugin_installs_and_service_pushes_land_in_the_feed(session_factory: Any) -> None:
    feed, bus = _feed(session_factory, _Clock()), _Bus()
    rec = NotificationRecorder(event_bus=bus, feed=feed)
    await rec.start()
    await bus.emit(
        "plugin.operation",
        {"user_id": "u1", "id": "op1", "plugin_id": "files", "kind": "install", "status": "installing"},
    )
    await bus.emit(
        "plugin.operation",
        {
            "user_id": "u1",
            "id": "op1",
            "plugin_id": "files",
            "kind": "install",
            "status": "failed",
            "device_id": "d1",
            "error": {"message": "No space left"},
        },
    )
    pushed: list[str] = []

    class _Inner:
        async def notify(self, user_id: str, title: str, body: str, data: dict[str, Any]) -> None:
            pushed.append(title)

    notifier = RecordingNotifier(inner=_Inner(), feed=feed)
    await notifier.notify(
        "u1", "Training finished", "took 2 h", {"type": "watch", "watch_id": "w1", "event": "finished"}
    )
    await notifier.notify(
        "u1", "Helper needs you", "model question text", {"type": "agent", "agent_id": "a1", "event": "question"}
    )
    await notifier.notify(
        "u1", "Morning check", "It did not finish.", {"type": "schedule", "schedule_id": "s1", "event": "failed"}
    )
    await notifier.notify("u1", "Something else", "x", {"type": "other"})
    items = {i.kind: i for i in (await feed.page("u1")).items}
    assert set(items) == {
        NotificationKind.PLUGIN_FAILED,
        NotificationKind.WATCH,
        NotificationKind.AGENT,
        NotificationKind.SCHEDULE,
    }
    scheduled = items[NotificationKind.SCHEDULE]
    assert (scheduled.subject_id, scheduled.level) == ("s1", NotificationLevel.ERROR)
    assert items[NotificationKind.PLUGIN_FAILED].title == "files could not be installed"
    assert items[NotificationKind.PLUGIN_FAILED].body == "No space left"
    assert (
        items[NotificationKind.WATCH].subject_id == "w1"
        and items[NotificationKind.WATCH].level is NotificationLevel.INFO
    )
    assert items[NotificationKind.AGENT].body == "Open the agent to see it", "model text is never stored"
    assert items[NotificationKind.AGENT].level is NotificationLevel.ATTENTION
    assert pushed == ["Training finished", "Helper needs you", "Morning check", "Something else"], "pushes still go out"
    await rec.stop()


@pytest.mark.asyncio
async def test_retention_count_limit_paging_and_read(session_factory: Any) -> None:
    clock = _Clock()
    feed = _feed(session_factory, clock, max_per_user=12, retention_days=2)

    def entry(n: int) -> NewNotification:
        return NewNotification(user_id="u1", kind=NotificationKind.WATCH, title=f"n{n}")

    await feed.record(entry(0))
    clock.tick(days=3)
    for n in range(1, 16):
        clock.tick(minutes=1)
        await feed.record(entry(n))
    page = await feed.page("u1", limit=10)
    assert [i.title for i in page.items] == [f"n{n}" for n in range(15, 5, -1)]
    assert page.unread == 12 and page.next_before is not None
    rest = await feed.page("u1", limit=10, before=page.next_before)
    assert [i.title for i in rest.items] == ["n5", "n4"] and rest.next_before is None, "n0 expired, n1-n3 over the cap"

    out = await feed.mark_read("u1", ids=[page.items[0].id, "someone-elses"])
    assert out.updated == 1 and out.unread == 11
    assert (await feed.mark_read("u2", everything=True)).updated == 0
    assert (await feed.mark_read("u1", everything=True)).unread == 0
    long = await feed.record(NewNotification(user_id="u1", kind=NotificationKind.WATCH, title="x" * 500, body="a\nb"))
    assert long is not None and len(long.title) == 200 and long.body == "a b"


@pytest.mark.asyncio
async def test_a_switched_off_feed_records_nothing(session_factory: Any) -> None:
    feed, bus = _feed(session_factory, _Clock(), enabled=False), _Bus()
    rec = NotificationRecorder(event_bus=bus, feed=feed)
    await rec.start()
    assert bus.handlers == {}
    assert await feed.record(NewNotification(user_id="u1", kind=NotificationKind.WATCH, title="x")) is None


def _reg(client: TestClient, email: str) -> tuple[dict[str, str], str]:
    body = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"}).json()
    me = client.get(f"{API}/auth/me", headers={"Authorization": "Bearer " + body["access_token"]}).json()
    return {"Authorization": "Bearer " + body["access_token"]}, str(me["id"])


def test_routes_are_owner_only(tmp_path: Path) -> None:
    app = create_application(isolated_config(tmp_path))
    with TestClient(app) as client:
        (alice, alice_id), (bob, _) = _reg(client, "alice-nf@example.com"), _reg(client, "bob-nf@example.com")
        feed = app.state.context.notification_feed

        async def seed() -> str:
            view = await feed.record(
                NewNotification(user_id=alice_id, kind=NotificationKind.WATCH, title="Training finished")
            )
            assert view is not None
            return view.id

        nid = client.portal.call(seed)
        page = client.get(f"{API}/notifications", headers=alice).json()
        assert [i["title"] for i in page["items"]] == ["Training finished"] and page["unread"] == 1
        assert client.get(f"{API}/notifications", headers=bob).json() == {"items": [], "unread": 0, "next_before": None}
        assert client.post(f"{API}/notifications/read", json={"ids": [nid]}, headers=bob).json()["updated"] == 0
        assert client.post(f"{API}/notifications/read", json={"ids": [nid]}, headers=alice).json() == {
            "updated": 1,
            "unread": 0,
        }
        assert client.post(f"{API}/notifications/read", json={"all": True}, headers=alice).json()["updated"] == 0
        assert client.get(f"{API}/notifications?limit=0", headers=alice).status_code == 422
        assert client.get(f"{API}/notifications").status_code in (401, 403)
