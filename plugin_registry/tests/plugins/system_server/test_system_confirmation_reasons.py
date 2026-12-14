"""system_server 1.0.1: every capability that asks first says why (``confirmationReason``), the dialog shows it."""

from __future__ import annotations

import pytest
from registry_kit import latest_manifest, load_artifact

PLUGIN = load_artifact("system_server", "system_server_plugin")
CAPABILITIES = [
    "system.info",
    "system.cpu",
    "system.memory",
    "system.disk",
    "process.list",
    "process.kill",
    "network.check",
    "service.status",
]
ASKS_FIRST = {"network.check", "process.kill", "process.list"}


def _spec(cap: str) -> dict:
    return next(c for c in latest_manifest("system_server")["capabilities"] if c["id"] == cap)


def test_the_manifest_lists_exactly_the_capabilities_the_code_answers_to() -> None:
    assert sorted(CAPABILITIES) == sorted(c["id"] for c in latest_manifest("system_server")["capabilities"])
    assert sorted(CAPABILITIES) == sorted(PLUGIN.CAPABILITIES)


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_a_capability_asks_first_exactly_when_it_is_meant_to_and_says_why(cap: str) -> None:
    spec = _spec(cap)
    assert bool(spec.get("requireConfirmation")) is (cap in ASKS_FIRST), cap
    reason = str(spec.get("confirmationReason") or "").strip()
    assert bool(reason) is (cap in ASKS_FIRST), f"{cap}: a reason only where it asks"
    if reason:
        assert len(reason) >= 30, f"{cap}: say what PAI wants to do"


def test_system_disk_declares_the_filesystem_permission_for_its_path_parameter() -> None:
    spec = _spec("system.disk")
    assert "path" in spec["parameters"]["properties"]
    assert "filesystem" in spec["permissions"] and "filesystem" in latest_manifest("system_server")["permissions"]


def test_system_disk_still_refuses_a_relative_or_missing_path() -> None:
    import asyncio

    plugin = PLUGIN.create_plugin({})
    assert asyncio.run(plugin.invoke("system.disk", {"path": "relative"}))["error"] == "bad_parameter"
    assert asyncio.run(plugin.invoke("system.disk", {"path": "/definitely/not/here"}))["error"] == "file_not_found"
