"""An unknown or missing device name must give the user the list of their devices, not an AttributeError."""

from types import SimpleNamespace

import pytest

from pai.devices.models import DeviceType
from pai.watch.handlers import _resolve_device


def _service(*devices):
    async def list_devices(user_id):
        return list(devices)

    return SimpleNamespace(_devices=SimpleNamespace(list_devices=list_devices))


def _dev(i, name, kind=DeviceType.LINUX if hasattr(DeviceType, "LINUX") else next(iter(DeviceType))):
    return SimpleNamespace(id=i, name=name, device_type=kind)


async def test_unknown_name_lists_the_devices():
    svc = _service(_dev("a", "Laptop"), _dev("b", "catanzaro"))
    with pytest.raises(ValueError) as e:
        await _resolve_device(svc, "u", "My cloud server", None)
    assert "My cloud server" in str(e.value) and "Laptop (" in str(e.value) and "catanzaro (" in str(e.value)


async def test_no_device_and_no_source_asks_which():
    with pytest.raises(ValueError, match="Which device"):
        await _resolve_device(_service(_dev("a", "Laptop")), "u", None, None)


async def test_name_and_id_resolve():
    svc = _service(_dev("a", "Laptop"))
    assert await _resolve_device(svc, "u", "laptop", None) == "a"
    assert await _resolve_device(svc, "u", "a", None) == "a"
