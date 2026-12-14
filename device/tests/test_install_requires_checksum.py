"""A plugin package without a published SHA-256 is never installed (ISS-0025)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pai_device.agent.agent import DeviceAgent


class _Api:
    def __init__(self, sha256: dict[str, str]) -> None:
        self._sha256 = sha256

    async def fetch_manifest(self, plugin_id: str, version: str) -> dict[str, Any]:
        return {"schemaVersion": 1, "id": plugin_id, "name": plugin_id}

    async def fetch_plugin_info(self, plugin_id: str, version: str) -> dict[str, Any]:
        return {}

    def version_entry(self, info: dict[str, Any]) -> dict[str, Any]:
        return {"artifacts": {"linux": "/pkg"}, "sha256": self._sha256}

    async def download_artifact(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"package-bytes")


def _agent(tmp_path: Path, sha256: dict[str, str], installed: list[str]) -> Any:
    async def install(*args: Any) -> None:
        installed.append(args[0])

    return SimpleNamespace(
        api=_Api(sha256),
        config=SimpleNamespace(
            platform="linux", device_type="desktop", data_dir=tmp_path, state_dir=tmp_path, plugin_dir=tmp_path
        ),
        plugins=SimpleNamespace(install=install),
    )


async def test_missing_checksum_refuses_the_install(tmp_path: Path) -> None:
    installed: list[str] = []
    agent = _agent(tmp_path, {}, installed)
    with pytest.raises(RuntimeError, match="no SHA256"):
        await DeviceAgent._install_plugin(agent, "p", "1.0.0")
    assert installed == []


async def test_wrong_checksum_still_refuses(tmp_path: Path) -> None:
    installed: list[str] = []
    agent = _agent(tmp_path, {"linux": "0" * 64}, installed)
    with pytest.raises(RuntimeError, match="mismatch"):
        await DeviceAgent._install_plugin(agent, "p", "1.0.0")
    assert installed == []
