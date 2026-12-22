"""AlertService (PAI-OBS-010): open/refresh/resolve per rule and subject, skipped signals, acknowledge/resolve,
request counting from the bus, admin feed entries, live events, rule changes and pruning."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from pai.alerts.models import AlertState, DeviceSignal, ResolvedBy, RuleUpdate, Signals
from pai.alerts.service import AlertNotFoundError, AlertService
from pai.config.models.alerts import AlertRuleName, AlertsConfig, AlertSeverity
from pai.event_bus.events import EventType
from pai.notifications.feed import NewNotification, NotificationKind, NotificationLevel, SubjectType
from pai.storage.models import AlertModel, UserModel
from pai_bus import Event


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class _Signals:
    def __init__(self) -> None:
        self.value = Signals(devices=[])

    async def read(self) -> Signals:
        return self.value.model_copy(deep=True)


class _Feed:
    enabled = True

    def __init__(self) -> None:
        self.entries: list[NewNotification] = []

    async def record(self, entry: NewNotification, *, replace_request: bool = False) -> None:
        self.entries.append(entry)


class _Bus:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.published: list[tuple[str, dict[str, Any]]] = []

    async def subscribe(self, event_type: Any, handler: Any) -> str:
        self.handlers[str(event_type)] = handler
        return str(event_type)

    async def unsubscribe(self, subscription_id: str) -> bool:
        return self.handlers.pop(subscription_id, None) is not None

    async def publish(self, event_type: EventType, data: dict[str, Any] | None = None, **kw: Any) -> str:
        self.published.append((event_type.value, data or {}))
        return "e"


async def _admins(session_factory: Any) -> None:
    async with session_factory() as s:
        s.add(UserModel(id="a1", email="admin@example.com", hashed_password="x", is_admin=True))
        s.add(UserModel(id="u1", email="user@example.com", hashed_password="x", is_admin=False))
        await s.commit()


def _offline(clock: _Clock, minutes: float, dev: str = "d1", name: str = "Desk Linux") -> DeviceSignal:
    return DeviceSignal(id=dev, name=name, online=False, last_seen=clock.now - timedelta(minutes=minutes))


@pytest.fixture
async def kit(session_factory: Any) -> Any:
    await _admins(session_factory)
    clock, signals, feed, bus = _Clock(), _Signals(), _Feed(), _Bus()
    service = AlertService(
        session_factory=session_factory, config=AlertsConfig(), signals=signals, feed=feed, event_bus=bus, clock=clock
    )

    class Kit:
        pass

    k = Kit()
    k.service, k.clock, k.signals, k.feed, k.bus, k.sessions = service, clock, signals, feed, bus, session_factory
    return k


async def _rows(kit: Any) -> list[AlertModel]:
    async with kit.sessions() as s:
        return list((await s.execute(select(AlertModel).order_by(AlertModel.first_seen_at))).scalars())


async def test_fires_once_refreshes_then_resolves_when_the_condition_clears(kit: Any) -> None:
    kit.signals.value = Signals(devices=[_offline(kit.clock, 11)])
    report = await kit.service.check()
    assert report.fired == 1
    rows = await _rows(kit)
    assert len(rows) == 1 and rows[0].state == "firing" and rows[0].title == "Device Desk Linux went offline"
    # only admins get the feed entry, as an alert, with the device attached
    assert [e.user_id for e in kit.feed.entries] == ["a1"]
    entry = kit.feed.entries[0]
    assert entry.kind == NotificationKind.ALERT and entry.subject_type == SubjectType.ALERT
    assert entry.level == NotificationLevel.ATTENTION and entry.device_id == "d1" and entry.subject_id == rows[0].id
    assert kit.bus.published[-1][0] == "alert.changed" and kit.bus.published[-1][1]["change"] == "fired"

    kit.clock.now += timedelta(minutes=5)
    kit.signals.value = Signals(devices=[_offline(kit.clock, 16)])
    report = await kit.service.check()
    assert (report.fired, report.still_open) == (0, 1)
    rows = await _rows(kit)
    assert len(rows) == 1 and rows[0].detail == "Offline for 16 minutes"
    assert len(kit.feed.entries) == 1  # no repeat news while it stays open

    kit.signals.value = Signals(devices=[DeviceSignal(id="d1", name="Desk Linux", online=True)])
    report = await kit.service.check()
    assert report.resolved == 1
    rows = await _rows(kit)
    assert rows[0].state == "resolved" and rows[0].resolved_by == ResolvedBy.AUTO.value
    assert kit.feed.entries[-1].title == "Device Desk Linux came back online"
    assert kit.feed.entries[-1].level == NotificationLevel.INFO


async def test_a_missing_signal_never_resolves_open_alerts(kit: Any) -> None:
    kit.signals.value = Signals(devices=[_offline(kit.clock, 30)])
    await kit.service.check()
    kit.signals.value = Signals(devices=None)
    report = await kit.service.check()
    assert AlertRuleName.DEVICE_OFFLINE in report.skipped
    assert (await _rows(kit))[0].state == "firing"
    assert any(r.skipped for r in (await kit.service.rules()).rules if r.rule == AlertRuleName.DEVICE_OFFLINE)


async def test_old_offline_device_does_not_open_but_keeps_an_open_alert(kit: Any) -> None:
    kit.signals.value = Signals(devices=[_offline(kit.clock, 60 * 24 * 30)])
    assert (await kit.service.check()).fired == 0
    kit.signals.value = Signals(devices=[_offline(kit.clock, 20)])
    await kit.service.check()
    kit.clock.now += timedelta(days=30)
    kit.signals.value = Signals(devices=[_offline(kit.clock, 60 * 24 * 30)])
    report = await kit.service.check()
    assert report.still_open == 1 and (await _rows(kit))[0].state == "firing"


async def test_acknowledge_keeps_it_open_and_resolve_by_hand(kit: Any) -> None:
    kit.signals.value = Signals(devices=[_offline(kit.clock, 30)])
    await kit.service.check()
    alert_id = (await _rows(kit))[0].id
    view = await kit.service.acknowledge(alert_id, "a1")
    assert view.state == AlertState.ACKNOWLEDGED and view.acknowledged_by == "a1"
    assert (await kit.service.check()).still_open == 1  # acknowledged still counts as open
    view = await kit.service.resolve(alert_id, "a1")
    assert view.state == AlertState.RESOLVED and view.resolved_by == "a1"
    # the condition still holds: the next check opens a NEW alert
    assert (await kit.service.check()).fired == 1
    assert len(await _rows(kit)) == 2
    with pytest.raises(AlertNotFoundError):
        await kit.service.acknowledge("nope", "a1")


async def test_switching_a_rule_off_resolves_its_open_alerts_without_news(kit: Any) -> None:
    kit.signals.value = Signals(devices=[_offline(kit.clock, 30)])
    await kit.service.check()
    before = len(kit.feed.entries)
    kit.service.apply_config(kit.service.updated_config(AlertRuleName.DEVICE_OFFLINE, RuleUpdate(enabled=False)))
    report = await kit.service.check()
    assert report.resolved == 1
    row = (await _rows(kit))[0]
    assert row.state == "resolved" and row.resolved_by == ResolvedBy.RULE_OFF.value
    assert len(kit.feed.entries) == before


async def test_notify_off_means_no_feed_entries(kit: Any) -> None:
    kit.service.apply_config(kit.service.updated_config(AlertRuleName.DEVICE_OFFLINE, RuleUpdate(notify=False)))
    kit.signals.value = Signals(devices=[_offline(kit.clock, 30)])
    assert (await kit.service.check()).fired == 1
    assert kit.feed.entries == []
    assert kit.bus.published  # the admin panel still hears about it


async def test_severity_comes_from_the_rule_and_maps_to_the_feed_level(kit: Any) -> None:
    kit.service.apply_config(
        kit.service.updated_config(AlertRuleName.DEVICE_OFFLINE, RuleUpdate(severity=AlertSeverity.CRITICAL))
    )
    kit.signals.value = Signals(devices=[_offline(kit.clock, 30)])
    await kit.service.check()
    assert (await _rows(kit))[0].severity == "critical"
    assert kit.feed.entries[0].level == NotificationLevel.ERROR


async def test_request_failures_are_counted_from_the_bus_in_the_window(kit: Any) -> None:
    await kit.service.start()
    try:
        assert set(kit.bus.handlers) == {EventType.DAG_COMPLETED.value, EventType.DAG_FAILED.value}
        for _ in range(3):
            await kit.bus.handlers["dag.completed"](Event(event_type="dag.completed", data={"failed": 0}))
        await kit.bus.handlers["dag.completed"](Event(event_type="dag.completed", data={"failed": 2}))
        for _ in range(4):
            await kit.bus.handlers["dag.failed"](Event(event_type="dag.failed", data={"error": "cycle"}))
        window = kit.service.request_window()
        assert (window.total, window.failed) == (8, 5)
        report = await kit.service.check()
        assert report.fired == 1
        assert any(r.rule == "request_failures" for r in await _rows(kit))
        kit.clock.now += timedelta(minutes=16)
        assert kit.service.request_window().total == 0
        await kit.service.check()
        assert all(r.state == "resolved" for r in await _rows(kit) if r.rule == "request_failures")
    finally:
        await kit.service.stop()
    assert kit.bus.handlers == {}


async def test_page_filters_and_counts(kit: Any) -> None:
    kit.signals.value = Signals(devices=[_offline(kit.clock, 30, "d1", "A"), _offline(kit.clock, 30, "d2", "B")])
    await kit.service.check()
    first = (await _rows(kit))[0].id
    await kit.service.acknowledge(first, "a1")
    page = await kit.service.page(open_only=True)
    assert (page.firing, page.acknowledged, len(page.items)) == (1, 1, 2)
    assert len((await kit.service.page(state=AlertState.ACKNOWLEDGED)).items) == 1
    assert len((await kit.service.page(rule=AlertRuleName.SERVER_QUOTA)).items) == 0
    assert len((await kit.service.page(severity=AlertSeverity.WARNING)).items) == 2
    one = await kit.service.page(limit=1)
    assert len(one.items) == 1 and one.next_before is not None


async def test_prune_drops_old_resolved_alerts_only(kit: Any) -> None:
    kit.signals.value = Signals(devices=[_offline(kit.clock, 30, "d1", "A"), _offline(kit.clock, 30, "d2", "B")])
    await kit.service.check()
    await kit.service.resolve((await _rows(kit))[0].id, "a1")
    kit.clock.now += timedelta(days=91)
    assert await kit.service.prune() == 1
    rows = await _rows(kit)
    assert len(rows) == 1 and rows[0].state == "firing"


async def test_rules_view_lists_every_rule_with_open_counts(kit: Any) -> None:
    kit.signals.value = Signals(devices=[_offline(kit.clock, 30)])
    await kit.service.check()
    out = await kit.service.rules()
    assert [r.rule for r in out.rules] == list(AlertRuleName)
    dev = next(r for r in out.rules if r.rule == AlertRuleName.DEVICE_OFFLINE)
    assert dev.open == 1 and dev.name == "Device offline" and dev.unit == "minutes"
    assert dev.description == "A paired device has been offline for 10 minutes"
    assert out.last_check_at == kit.clock.now


def test_updated_config_validates_and_does_not_apply() -> None:
    service = AlertService(session_factory=lambda: None, signals=_Signals())
    new = service.updated_config(AlertRuleName.USAGE_NEAR_LIMIT, RuleUpdate(threshold=95))
    assert new.rules.usage_near_limit.threshold == 95
    assert service.config.rules.usage_near_limit.threshold == 80
