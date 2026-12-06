"""A reconnect must not be undone by the old socket's cleanup (device showed offline while connected)."""
import pytest

from pai.config.models.event_bus import EventBusConfig
from pai.devices.manager import DeviceManager
from pai.devices.models import DeviceStatus
from pai.event_bus.bus import EventBus
from tests.devices.test_reinstall_dedupe import _reg


class FakeConn:
    connected = True

    async def disconnect(self):
        self.connected = False

    async def send(self, frame):
        pass


@pytest.fixture
async def dm():
    m = DeviceManager(session_factory=None, event_bus=EventBus(EventBusConfig()))
    await m.initialize()
    return m


async def test_stale_detach_keeps_new_connection(dm):
    dev = await dm.register(_reg(), "u1")
    old, new = FakeConn(), FakeConn()
    await dm.attach_connection(dev.id, old)
    await dm.attach_connection(dev.id, new)          # reconnect replaces the old socket
    await dm.detach_connection(dev.id, old)          # old handler's finally runs late
    assert await dm.is_connected(dev.id)
    assert (await dm.get(dev.id)).status == DeviceStatus.ONLINE


async def test_detach_of_current_connection_marks_offline(dm):
    dev = await dm.register(_reg(), "u1")
    conn = FakeConn()
    await dm.attach_connection(dev.id, conn)
    await dm.detach_connection(dev.id, conn)
    assert not await dm.is_connected(dev.id)
    assert (await dm.get(dev.id)).status == DeviceStatus.OFFLINE
