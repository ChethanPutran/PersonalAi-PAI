"""The agent tells the backend which protocol features it understands at registration (`metadata.features`)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from pai_device.agent.agent import DEVICE_FEATURES, DeviceAgent


class _Api:
    """Records the registration payload and answers with a fixed device id."""

    enrolled_device_id = None
    device_id: str | None = None

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    async def register(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.payloads.append(payload)
        return {"device_id": "dev-1", "message": "ok"}


@pytest.mark.asyncio
async def test_registration_lists_transfer_pause_so_the_backend_may_pause_its_transfers(tmp_path: Path) -> None:
    """Without "transfer.pause" the backend refuses to pause a transfer on this device (ISS-0373)."""
    api = _Api()
    config = SimpleNamespace(
        device_name="Desk",
        device_type="desktop",
        app_version="1.0.0",
        runtime_version="1.0.0",
        platform="linux",
        os_version="6.8",
        architecture="x86_64",
        hostname="desk",
    )
    agent = SimpleNamespace(api=api, config=config, device_id_file=tmp_path / "device_id", device_id=None)
    # A stand-in with only what registration reads: the real agent starts plugins, sockets and threads.
    await DeviceAgent._register(cast(DeviceAgent, agent))
    assert "transfer.pause" in DEVICE_FEATURES
    assert api.payloads[0]["device"]["metadata"]["features"] == list(DEVICE_FEATURES)
    assert (tmp_path / "device_id").read_text() == "dev-1"
