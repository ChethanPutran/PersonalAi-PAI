"""A chat request that names a service the user has not connected comes back with an offer to connect it."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from tests.integrations.fake_service import GOOD_TOKEN, FakeService

API = "/api/v1"
WEB = {
    "name": "Web",
    "device_type": "desktop",
    "app_version": "1.0.0",
    "runtime_version": "1.0.0",
    "platform": "linux",
    "platform_version": "6",
    "os_version": "6.1",
    "architecture": "x86_64",
}
NEW = [{"id": "demo", "name": "Demo", "reconnect": False}]
AGAIN = [{"id": "demo", "name": "Demo", "reconnect": True}]


async def test_a_reply_offers_the_named_service_until_it_is_connected(
    app: FastAPI, service: FakeService, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = app.state.context

    async def answered(**_: Any) -> dict[str, Any]:
        reply = {"task_id": "t1", "capability": "chat.reply", "status": "completed", "reply": "I cannot see that."}
        return {"status": "completed", "request_id": "r1", "results": [reply], "failed": []}

    monkeypatch.setattr(context.orchestrator, "run", answered)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://pai") as pai:
        account = {"email": "ana@example.com", "password": "correct-horse-1"}
        token = (await pai.post(f"{API}/auth/register", json=account)).json()["access_token"]
        pai.headers["Authorization"] = f"Bearer {token}"
        ana = (await pai.get(f"{API}/account/profile")).json()["id"]
        device = (await pai.post(f"{API}/devices/register", json={"device": WEB})).json()["device_id"]

        async def offers(message: str) -> list[dict[str, Any]]:
            answer = await pai.post(f"{API}/chat", json={"device_id": device, "message": message})
            assert answer.status_code == 200, answer.text
            shown: list[dict[str, Any]] = answer.json()["connect"]
            return shown

        assert await offers("find my trip plan in demo, please") == NEW
        assert await offers("make a demonstration of my trip plan") == []  # not the name, only its first letters
        await context.integrations.connect(ana, "demo", GOOD_TOKEN)
        assert await offers("find my trip plan in Demo") == []
        service.token = "another"
        with pytest.raises(Exception, match="Connect it again"):
            await context.integrations.call(ana, "demo", "search", {"query": "trip"})
        assert await offers("find my trip plan in Demo") == AGAIN
        assert await offers("/help demo") == []
