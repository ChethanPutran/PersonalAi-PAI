"""A reconnect must not be undone by the old socket's cleanup (device showed offline while connected)."""

import pytest

from pai.devices.manager import DeviceManager
from pai.devices.models import DeviceStatus
from pai.devices.websocket import WS_CLOSE_NORMAL, WS_CLOSE_REPLACED, WebSocketDeviceConnection
from pai_bus import EventBus, EventBusConfig
from tests.devices.test_reinstall_dedupe import _reg


class FakeConn:
    connected = True

    async def disconnect(self):
        self.connected = False

    async def close_replaced(self):
        await self.disconnect()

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
    await dm.attach_connection(dev.id, new)  # reconnect replaces the old socket
    await dm.detach_connection(dev.id, old)  # old handler's finally runs late
    assert await dm.is_connected(dev.id)
    assert (await dm.get(dev.id)).status == DeviceStatus.ONLINE


async def test_detach_of_current_connection_marks_offline(dm):
    dev = await dm.register(_reg(), "u1")
    conn = FakeConn()
    await dm.attach_connection(dev.id, conn)
    await dm.detach_connection(dev.id, conn)
    assert not await dm.is_connected(dev.id)
    assert (await dm.get(dev.id)).status == DeviceStatus.OFFLINE


class FakeSocket:
    def __init__(self):
        self.closed_with = []

    async def close(self, code):
        self.closed_with.append(code)


async def test_a_replaced_socket_is_told_so_and_an_ordinary_close_is_not(dm):
    """Two copies of the app with one device id: the older one must learn it was replaced, or both reconnect for ever."""
    dev = await dm.register(_reg(), "u1")
    old, new = FakeSocket(), FakeSocket()
    first, second = WebSocketDeviceConnection(dev.id, old), WebSocketDeviceConnection(dev.id, new)
    await first.connect()
    await dm.attach_connection(dev.id, first)
    await second.connect()
    await dm.attach_connection(dev.id, second)
    await dm.detach_connection(dev.id, first)  # the old handler's cleanup must not close it a second time
    assert old.closed_with == [WS_CLOSE_REPLACED] and new.closed_with == []

    await dm.disconnect(dev.id)
    assert new.closed_with == [WS_CLOSE_NORMAL]
