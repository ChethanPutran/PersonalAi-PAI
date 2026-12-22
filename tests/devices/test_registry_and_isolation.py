"""DeviceRegistry behaviour, the device package's no-import rule and the renamed wire names (ISS-0026, ISS-0024)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from pai.common.enums.device import (
    DeviceArchitecture,
    DeviceMessageType,
    DevicePlatform,
    DeviceType,
)
from pai.devices.models import DeviceCapability, DeviceFilter, DeviceInfo, DeviceMessage, DeviceStatus
from pai.devices.registry import DeviceRegistry

REPO = Path(__file__).resolve().parents[2]


def _device(device_id: str, user_id: str = "u1", capabilities: list[DeviceCapability] | None = None) -> DeviceInfo:
    return DeviceInfo(
        id=device_id,
        name=device_id,
        app_version="1",
        runtime_version="1",
        user_id=user_id,
        platform=DevicePlatform.LINUX,
        architecture=DeviceArchitecture.X86_64,
        device_type=DeviceType.DESKTOP,
        capabilities=capabilities or [],
    )


def test_pai_device_never_imports_pai() -> None:
    """The device package only speaks the public API: no `import pai` / `from pai...` anywhere under device/src."""
    offenders: list[str] = []
    for path in (REPO / "device" / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            offenders += [f"{path.relative_to(REPO)}: {n}" for n in names if n == "pai" or n.startswith("pai.")]
    assert offenders == []


async def test_registry_register_update_unregister_and_owner_filter() -> None:
    reg = DeviceRegistry()
    first = await reg.register(_device("a"))
    await reg.register(_device("b", user_id="u2"))

    updated = _device("a")
    updated.name = "renamed"
    again = await reg.register(updated)
    assert again.registered_at == first.registered_at
    stored = await reg.get("a")
    assert stored is not None and stored.name == "renamed"

    assert {d.id for d in await reg.all()} == {"a", "b"}
    assert [d.id for d in await reg.all("u2")] == ["b"]
    assert await reg.unregister("a") is True
    assert await reg.unregister("a") is False
    with pytest.raises(KeyError):
        await reg.require("a")


async def test_registry_find_by_capability_status_and_heartbeat() -> None:
    reg = DeviceRegistry()
    await reg.register(_device("cam", capabilities=[DeviceCapability(name="camera.capture")]))
    await reg.register(_device("plain"))

    found = await reg.find(DeviceFilter(capability="camera.capture"))
    assert [d.id for d in found] == ["cam"]

    assert (await reg.update_status("plain", "online")).status == DeviceStatus.ONLINE
    assert [d.id for d in await reg.find(DeviceFilter(status=DeviceStatus.ONLINE))] == ["plain"]
    assert (await reg.heartbeat("cam")).last_seen is not None
    with pytest.raises(KeyError):
        await reg.heartbeat("missing")


def test_wire_names_are_spelled_correctly() -> None:
    assert DeviceMessageType.STREAM_FRAME.value == "stream.frame"  # the wire value never changed
    assert "success" in DeviceMessage.model_fields
    assert "sucess" not in DeviceMessage.model_fields
