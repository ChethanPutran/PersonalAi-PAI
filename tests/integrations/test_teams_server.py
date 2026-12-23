"""PAI's own Teams server, asked through the ordinary service client; Microsoft is a stand-in."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx2
import pytest
import pytest_asyncio

from pai.common.enums.integrations import SignInClient
from pai.integrations.catalog import ConnectorSpec, load_connectors
from pai.integrations.client import ServiceCallError, ServiceClient
from pai.integrations.servers import teams
from pai.integrations.servers.local import LocalServers
from pai.integrations.tools import offered_tools
from tests.integrations.fake_microsoft import FakeMicrosoft

CHAT_ID, CHANNEL_ID = "19:2da4c29f@thread.v2", "19:4a95f7d8@thread.tacv2"
HTML = '<p>Hi&nbsp;<at id="0">Ana</at>,</p><p>see <b>below</b> <emoji alt="👍"></emoji></p>'
MESSAGE = {
    **{"messageType": "message", "createdDateTime": "2026-04-30T10:00:00Z"},
    **{"from": {"user": {"displayName": "Dana"}}, "body": {"contentType": "html", "content": HTML}},
}
CHAT = {
    **{"id": CHAT_ID, "topic": None, "chatType": "oneOnOne", "lastMessagePreview": MESSAGE},
    "members": [{"displayName": "Ana"}, {"displayName": None, "email": "dana@example.com"}],
}


class Microsoft(FakeMicrosoft):
    """With two chats, one team and one channel."""

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        """What Graph says to one request."""
        path = request.url.path.removeprefix("/v1.0")
        if request.method == "POST":
            return httpx2.Response(201, json=MESSAGE)
        if path.endswith("/messages"):
            joined = {**MESSAGE, "messageType": "systemEventMessage"}
            return httpx2.Response(200, json={"value": [MESSAGE, joined, {**MESSAGE, "deletedDateTime": "x"}]})
        if path == "/me/chats":
            return httpx2.Response(200, json={"value": [{**CHAT, "topic": "Lunch", "members": []}, CHAT]})
        if path.startswith("/me/chats/"):
            return httpx2.Response(200, json=CHAT)
        named = {"id": "T1", "displayName": "General" if "/channels" in path else "Sales"}
        if path.endswith(("/joinedTeams", "/channels")):
            return httpx2.Response(200, json={"value": [named, {**named, "isArchived": True}]})
        return httpx2.Response(200, json=named)


@pytest.fixture
def microsoft() -> Microsoft:
    return Microsoft()


@pytest_asyncio.fixture
async def client(microsoft: Microsoft) -> AsyncIterator[ServiceClient]:
    running = LocalServers({f"https://{teams.HOST}": teams.build_app(httpx2.MockTransport(microsoft))})
    await running.start()
    yield ServiceClient(max_result_bytes=65536, mounts=running.mounts)
    await running.shutdown()


@pytest.fixture
def spec() -> ConnectorSpec:
    return load_connectors(Path(__file__).parents[2] / "connectors")["teams"]


async def test_the_connector_file_fits_the_server(spec: ConnectorSpec, client: ServiceClient) -> None:
    offered = offered_tools(spec, await client.list_tools(spec, "token"))
    assert set(offered) == set(spec.tools) and spec.client is SignInClient.MICROSOFT_WORK
    for name, rule in spec.tools.items():
        assert set(offered[name]["properties"]) == set(rule.parameters), name


async def test_finding_and_reading_a_chat(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    found = await client.call(spec, "list_chats", {"words": "Dana", "limit": 5}, "token")
    asked = microsoft.asked[-1].url
    assert asked.params["$expand"] == "members,lastMessagePreview" and asked.params["$top"] == "50"
    assert [(chat["chat_id"], chat["people"]) for chat in found["chats"]] == [(CHAT_ID, "Ana, dana@example.com")]
    assert len((await client.call(spec, "list_chats", {}, "token"))["chats"]) == 2

    read = await client.call(spec, "read_chat", {"chat_id": CHAT_ID}, "token")
    assert read["messages"] == [{"sender": "Dana", "sent": "2026-04-30T10:00:00Z", "text": "Hi Ana,\nsee below 👍"}]
    assert unquote(microsoft.asked[-1].url.path).endswith(f"/me/chats/{CHAT_ID}/messages")

    about = await client.call(spec, "get_chat", {"chat_id": CHAT_ID}, "token")
    assert about["people"] == "Ana, dana@example.com" and "last_message" not in about


async def test_teams_and_channels(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    assert [team["name"] for team in (await client.call(spec, "list_teams", {}, "token"))["teams"]] == ["Sales"]
    channels = await client.call(spec, "list_channels", {"team_id": "T1"}, "token")
    assert channels["channels"][0]["name"] == "General" and "email" not in microsoft.asked[-1].url.params["$select"]
    about = await client.call(spec, "get_channel", {"team_id": "T1", "channel_id": CHANNEL_ID}, "token")
    assert (about["team"], about["channel"]) == ("Sales", "General")


async def test_writing_a_message(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    plain = {"body": {"contentType": "text", "content": "a < b"}}
    await client.call(spec, "send_to_chat", {"chat_id": CHAT_ID, "text": "a < b"}, "token")
    assert unquote(microsoft.asked[-1].url.path) == f"/v1.0/chats/{CHAT_ID}/messages" and microsoft.sent == plain
    where = {"team_id": "T1", "channel_id": CHANNEL_ID}
    await client.call(spec, "post_to_channel", {**where, "text": "a < b"}, "token")
    assert unquote(microsoft.asked[-1].url.path) == f"/v1.0/teams/T1/channels/{CHANNEL_ID}/messages"
    assert microsoft.sent == plain


@pytest.mark.parametrize(
    ("tool", "arguments", "text"),
    [
        ("read_chat", {"chat_id": "../me"}, "not an id"),
        ("send_to_chat", {"chat_id": CHAT_ID, "text": " "}, "what to write"),
    ],
)
async def test_what_makes_no_sense_never_reaches_microsoft(
    tool: str, arguments: dict[str, Any], text: str, spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft
) -> None:
    with pytest.raises(ServiceCallError, match=text):
        await client.call(spec, tool, arguments, "token")
    assert not microsoft.asked
