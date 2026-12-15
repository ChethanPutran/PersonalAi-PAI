"""A call using a parameter the plugin lists as ``unsupported`` is refused with a clear error (PAI-ORCH-034 4.7).

One capability id has one contract on every platform; a platform that cannot honour one of its parameters (the desktop
``shell.exec`` has no ``cwd``) lists it in the capability's ``unsupported`` list, and the device agent answers a call
that uses it with ``unsupported_parameter`` instead of running the command somewhere else than the plan asked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pai_device.plugins import (
    UNSUPPORTED_PARAMETER,
    DevicePluginManager,
    InstalledPlugin,
    PluginAdapter,
    unsupported_parameters,
)

MANIFEST = {
    "id": "shell",
    "version": "1.0.4",
    "capabilities": [
        {"id": "shell.exec", "unsupported": ["cwd"]},
        {"id": "shell.other"},
    ],
}


class _Recorder(PluginAdapter):
    """An adapter that records what reached the plugin."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def start(self, manifest: dict[str, Any], artifact: Path, config: dict[str, Any]) -> None:
        return None

    async def invoke(self, capability: str, parameters: dict[str, Any]) -> Any:
        self.calls.append((capability, parameters))
        return {"ok": True}

    async def stop(self) -> None:
        return None


def test_the_listed_names_used_in_a_call_are_found() -> None:
    assert unsupported_parameters(MANIFEST, "shell.exec", {"command": "ls", "cwd": "/tmp"}) == ["cwd"]
    assert unsupported_parameters(MANIFEST, "shell.exec", {"command": "ls"}) == []
    assert unsupported_parameters(MANIFEST, "shell.other", {"cwd": "/tmp"}) == []
    assert unsupported_parameters(MANIFEST, "unknown.cap", {"cwd": "/tmp"}) == []
    assert unsupported_parameters({}, "shell.exec", {"cwd": "/tmp"}) == []


@pytest.mark.asyncio
async def test_the_device_refuses_the_call_and_the_plugin_never_sees_it(tmp_path: Path) -> None:
    manager = DevicePluginManager(tmp_path / "plugins")
    adapter = _Recorder()
    installed = InstalledPlugin(
        id="shell", version="1.0.4", dir=tmp_path, manifest=MANIFEST, artifact=tmp_path / "x", sha256=None
    )
    installed.adapter, installed.running = adapter, True
    manager._register(installed)

    refused = await manager.invoke("shell.exec", {"command": "ls", "cwd": "/tmp"})
    assert refused["ok"] is False and refused["error"] == UNSUPPORTED_PARAMETER
    assert refused["unsupported"] == ["cwd"] and "cwd" in refused["message"] and refused["hint"]
    assert adapter.calls == []

    assert await manager.invoke("shell.exec", {"command": "ls"}) == {"ok": True}
    assert adapter.calls == [("shell.exec", {"command": "ls"})]
