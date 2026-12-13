"""A reinstalled app (no stored device id) must not leave a duplicate device behind."""

import pytest

from pai.common.enums.device import DeviceArchitecture, DevicePlatform, DeviceType
from pai.config.models.event_bus import EventBusConfig
from pai.devices.manager import DeviceManager
from pai.devices.models import DeviceRegistration, DeviceRegistrationInfo, DeviceStatus
from pai.event_bus.bus import EventBus


def _reg(device_id=None, host="localhost"):
    return DeviceRegistration(
        device_id=device_id,
        device=DeviceRegistrationInfo(
            name=f"PAI {host}",
            device_type=next(iter(DeviceType)),
            app_version="1",
            runtime_version="1",
            platform=next(iter(DevicePlatform)),
            platform_version="1",
            os_version="1",
            architecture=next(iter(DeviceArchitecture)),
            hostname=host,
        ),
    )


@pytest.fixture
async def dm():
    m = DeviceManager(session_factory=None, event_bus=EventBus(EventBusConfig()))
    await m.initialize()
    return m


async def test_reinstall_reuses_offline_twin(dm):
    first = await dm.register(_reg(), "u1")
    await dm.update_status(first.id, DeviceStatus.OFFLINE)
    again = await dm.register(_reg(), "u1")
    assert again.id == first.id
    assert len(await dm.registry.all("u1")) == 1


async def test_online_twin_is_not_merged(dm):
    first = await dm.register(_reg(), "u1")
    second = await dm.register(_reg(), "u1")
    assert second.id != first.id


async def test_other_users_device_never_reused(dm):
    first = await dm.register(_reg(), "u1")
    await dm.update_status(first.id, DeviceStatus.OFFLINE)
    other = await dm.register(_reg(), "u2")
    assert other.id != first.id


async def test_restore_keeps_callers_id(dm):
    dev = await dm.register(_reg(device_id="my-fixed-id"), "u1")
    assert dev.id == "my-fixed-id"
