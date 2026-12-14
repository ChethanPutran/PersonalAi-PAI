"""Turning the terminal switch on or off is published on the event bus like the other device switches (ISS-0027)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pai.devices.manager import DeviceManager
from pai.event_bus.events import EventType


async def test_set_terminal_access_publishes_the_change(monkeypatch: pytest.MonkeyPatch) -> None:
    m = DeviceManager(session_factory=None, event_bus=None)
    published: list[tuple[Any, dict[str, Any]]] = []

    async def _with_session(fn: Any) -> Any:
        return SimpleNamespace(user_id="u1", allow_terminal=True)

    async def _publish(event: Any, data: dict[str, Any]) -> None:
        published.append((event, data))

    async def _not_connected(device_id: str) -> bool:
        return False

    monkeypatch.setattr(m, "_with_session", _with_session)
    monkeypatch.setattr(m, "_publish", _publish)
    monkeypatch.setattr(m, "is_connected", _not_connected)
    await m.set_terminal_access("d1", True)
    assert published == [
        (EventType.DEVICE_TERMINAL_CHANGED, {"device_id": "d1", "user_id": "u1", "allow_terminal": True})
    ]
