"""The admin Events tab shows device, plugin, user and audit events, not only task and DAG ones."""

import asyncio

import pytest

from pai.api.admin.audit_bridge import attach_audit_bridge
from pai.api.admin.events import ADMIN_PATTERNS
from pai.security.audit.logger import AuditLogger
from pai.security.audit.models import AuditEventType


class FakeBus:
    def __init__(self):
        self.published = []

    async def publish(self, name, data=None, **kw):
        self.published.append((str(name), data))


def test_every_family_is_streamed_and_recorded():
    for family in ("task", "dag", "device", "plugin", "managed_server", "agent", "user", "audit", "alert"):
        assert f"{family}.*" in ADMIN_PATTERNS


@pytest.mark.asyncio
async def test_audit_events_reach_the_bus_without_the_per_task_noise():
    bus, audit = FakeBus(), AuditLogger(None)
    attach_audit_bridge(audit, bus)
    audit.record(
        AuditEventType.PLUGIN_ENABLED,
        user_id="u1",
        plugin_id="files",
        device_id="d1",
        allowed=True,
        reason="enabled",
        metadata={"nested": {"x": 1}, "scope": "device"},
    )
    audit.record(AuditEventType.EXECUTION_STARTED, user_id="u1", plugin_id="files", capability="files.read")
    audit.record(
        AuditEventType.AUTHORIZATION_DENIED, user_id="u1", capability="shell.exec", allowed=False, reason="blocked"
    )
    await asyncio.sleep(0.05)
    names = [n for n, _ in bus.published]
    assert names == ["audit.plugin_enabled", "audit.authorization_denied"]
    data = bus.published[0][1]
    assert data["plugin_id"] == "files" and data["device_id"] == "d1" and data["metadata"] == {"scope": "device"}


def test_a_broken_listener_never_breaks_auditing():
    audit = AuditLogger(None)
    audit.add_listener(lambda e: 1 / 0)
    assert audit.record(AuditEventType.PLUGIN_ENABLED, user_id="u") is not None


def test_recording_outside_the_event_loop_is_a_no_op():
    bus, audit = FakeBus(), AuditLogger(None)
    attach_audit_bridge(audit, bus)
    audit.record(AuditEventType.PLUGIN_ENABLED, user_id="u")  # no running loop: nothing to publish to
    assert bus.published == []
