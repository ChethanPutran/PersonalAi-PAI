"""ISS-0442: the device agent's WebSocket sends its credential as an ``Authorization`` header, not ``?token=``."""

from __future__ import annotations

import asyncio

import pytest

from pai_device import transport


class FakeApi:
    async def ensure_token(self) -> str:
        return "tok-123"


def test_the_device_socket_url_carries_no_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []

    async def fake_connect(url: str, **kw: object) -> object:
        calls.append((url, kw))
        return object()

    monkeypatch.setattr(transport.websockets, "connect", fake_connect)
    ws = transport.WSClient("ws://h:8000/api/v1", FakeApi())
    asyncio.run(ws.connect("dev-1"))
    url, kw = calls[0]
    assert url == "ws://h:8000/api/v1/devices/dev-1/ws" and "tok-123" not in url
    assert kw["additional_headers"] == {"Authorization": "Bearer tok-123"}


def test_a_legacy_websockets_client_gets_extra_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    async def legacy_connect(url: str, **kw: object) -> object:
        if "additional_headers" in kw:
            raise TypeError("create_connection() got an unexpected keyword argument 'additional_headers'")
        calls.append(kw)
        return object()

    monkeypatch.setattr(transport.websockets, "connect", legacy_connect)
    asyncio.run(transport.connect_with_bearer("ws://h/x", "t"))
    assert calls[0]["extra_headers"] == {"Authorization": "Bearer t"}
