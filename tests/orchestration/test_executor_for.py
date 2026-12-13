"""Which executor a plugin runs on: artifact plugins run on a device (even `runtime.kind: server`), built-ins on the server."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pai.orchestration.capability_router import CapabilityRouter

pick = CapabilityRouter._executor_for


@pytest.mark.parametrize(
    "plugin,expected",
    [
        # browser_linux / files_server: python, runtime.kind=server, deviceTypes=[server], with a downloadable artifact
        (SimpleNamespace(runtimeKind="server", packageUrl="http://x/browser.zip", builtin=False), "device_executor"),
        (SimpleNamespace(runtimeKind="RuntimeKind.SERVER", packageUrl="http://x/f.zip"), "device_executor"),
        (SimpleNamespace(runtimeKind="native", packageUrl="http://x/camera.zip"), "device_executor"),
        # the agent plugin: provided by the backend itself, nothing to install
        (SimpleNamespace(runtimeKind="server", packageUrl=None, builtin=True), "server_executor"),
        (SimpleNamespace(runtimeKind="server", packageUrl="", builtin=True), "server_executor"),
        # no artifact: falls back to the declared kind, then to the server
        (SimpleNamespace(runtimeKind="device", packageUrl=None), "device_executor"),
        (SimpleNamespace(runtimeKind="server", packageUrl=None), "server_executor"),
        (SimpleNamespace(), "server_executor"),
    ],
)
def test_executor_for(plugin, expected):
    assert pick(plugin) == expected
