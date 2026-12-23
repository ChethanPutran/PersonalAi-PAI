"""The integrations routes on the real app: owner only, the token never comes back, errors say what to do."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from pai.security.audit.models import AuditEventType
from pai.security.tokens.device_scope import create_device_token
from pai.server.factory import create_application
from tests.integrations.fake_service import GOOD_TOKEN, FakeService
from tests.leaks.helpers import isolated_config

URL = "/api/v1/integrations"


async def sign_up(client: httpx.AsyncClient, name: str) -> dict[str, str]:
    """The headers of a new account."""
    account = {"email": f"{name}@example.com", "password": "correct-horse-1"}
    answer = await client.post("/api/v1/auth/register", json=account)
    return {"Authorization": "Bearer " + answer.json()["access_token"]}


def client_of(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://pai")


@dataclass
class Api:
    """The API as one signed-in user sees it."""

    client: httpx.AsyncClient
    app: FastAPI
    ana: dict[str, str]

    async def call(self, method: str, path: str = "", *, as_: dict[str, str] | None = None, **body: Any) -> Any:
        return await self.client.request(
            method, URL + path, headers=as_ or self.ana, json=body if method in ("POST", "PUT") else None
        )

    async def connected(self) -> dict[str, Any]:
        answer = await self.call("POST", "/demo/connect", token=GOOD_TOKEN)
        assert answer.status_code == 201, answer.text
        return answer.json()


@pytest_asyncio.fixture
async def api(app: FastAPI) -> AsyncIterator[Api]:
    async with client_of(app) as client:
        yield Api(client, app, await sign_up(client, "ana"))


async def test_a_service_is_connected_managed_and_disconnected(api: Api) -> None:
    (before,) = (await api.call("GET")).json()["services"]
    assert (before["id"], before["auth"], before["connection"]) == ("demo", "token", None) and before["token_help"]

    made = await api.connected()
    link = made["connection"]
    assert (link["account"], link["status"], link["tools_on"], link["tools_total"]) == ("ana-dev", "active", 9, 9)
    assert (await api.call("GET")).json()["services"] == [made]
    again = await api.call("POST", "/demo/connect", token=GOOD_TOKEN)
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "already_connected")

    mine = f"/{link['id']}"
    assert (await api.call("PUT", f"{mine}/tools/search", enabled=False)).status_code == 204
    tools = {t["name"]: t for t in (await api.call("GET", f"{mine}/tools")).json()["tools"]}
    assert not tools["search"]["enabled"] and tools["send"]["effect"] == "outward"
    assert "IGNORE" not in str(tools), "the service's own words are never shown"
    assert (await api.call("GET")).json()["services"][0]["connection"]["tools_on"] == 8
    assert (await api.call("PUT", f"{mine}/tools/nothing", enabled=False)).status_code == 404

    assert (await api.call("DELETE", mine)).status_code == 204
    assert (await api.call("GET")).json()["services"][0]["connection"] is None

    log = api.app.state.context.orchestrator.security_manager.audit_logger.repository.query(limit=50)
    changes = [e for e in log if e.event_type is AuditEventType.INTEGRATION_CHANGED]
    assert {e.reason for e in changes} == {"connected", "search switched off", "disconnected"}
    assert GOOD_TOKEN not in str(log)


async def test_only_a_token_that_works_is_kept_and_none_is_ever_shown(api: Api, service: FakeService) -> None:
    refused = await api.call("POST", "/demo/connect", token="wrong-token")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "auth")
    assert "wrong-token" not in refused.text
    assert (await api.call("POST", "/demo/connect")).json()["detail"]["code"] == "bad_token"
    assert (await api.call("POST", "/nothing/connect", token="x")).status_code == 404
    service.dead = True
    down = await api.call("POST", "/demo/connect", token=GOOD_TOKEN)
    assert (down.status_code, down.json()["detail"]["code"]) == (502, "unavailable")
    service.dead = False

    made = await api.connected()
    mine = f"/{made['connection']['id']}"
    assert (await api.call("PUT", f"{mine}/token", token="wrong-token")).status_code == 422
    assert (await api.call("PUT", f"{mine}/token", token=GOOD_TOKEN)).status_code == 204
    shown = [(await api.call("GET")).text, (await api.call("GET", f"{mine}/tools")).text, str(made)]
    assert not any(GOOD_TOKEN in text for text in shown)


async def test_nobody_else_reaches_a_connection(api: Api) -> None:
    mine = f"/{(await api.connected())['connection']['id']}"
    ben = await sign_up(api.client, "ben")
    calls: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", f"{mine}/tools", {}),
        ("PUT", f"{mine}/tools/search", {"enabled": False}),
        ("PUT", f"{mine}/token", {"token": GOOD_TOKEN}),
        ("DELETE", mine, {}),
    ]
    for method, path, body in calls:
        assert (await api.call(method, path, as_=ben, **body)).status_code == 404, path
    assert (await api.call("GET", as_=ben)).json()["services"][0]["connection"] is None
    device = {"Authorization": f"Bearer {create_device_token('u1', 'd1')}"}
    for headers in (device, {"Authorization": "Bearer nonsense"}):
        assert (await api.call("GET", as_=headers)).status_code in (401, 403)
    assert (await api.call("GET")).json()["services"][0]["connection"]["tools_on"] == 9


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_switched_off_it_says_so(tmp_path: Path, method: str) -> None:
    app = create_application(isolated_config(tmp_path))
    async with app.router.lifespan_context(app), client_of(app) as client:
        assert app.state.context.integrations is None
        headers = await sign_up(client, "ana")
        path = URL if method == "GET" else f"{URL}/github/connect"
        answer = await client.request(method, path, headers=headers, json={} if method == "POST" else None)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (403, "integrations_disabled")
