"""A service's own way to say "there is more" reaches the user (PAI-ORCH-047, step 4)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from pai.common.extent import part_of
from pai.integrations.catalog import load_connectors
from pai.integrations.client import ServiceClient
from pai.integrations.file_text import file_text
from pai.integrations.pages import with_extent
from pai.integrations.servers import onedrive, outlook, teams, youtube
from pai.integrations.servers.local import LocalServers
from tests.integrations.fake_microsoft import FakeMicrosoft

CONNECTORS = load_connectors(Path(__file__).parents[2] / "connectors")
ROWS = [{"id": str(n)} for n in range(3)]


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        ({"files": ROWS, "nextPageToken": "abc"}, "3, and there may be more"),
        ({"items": ROWS, "@odata.nextLink": "https://next"}, "3, and there may be more"),
        ({"results": ROWS, "has_more": True, "next_cursor": "x"}, "3, and there may be more"),
        ({"total_count": 134, "incomplete_results": False, "items": ROWS}, "3 of 134"),
        ({"issues": ROWS, "pageInfo": {"hasNextPage": True, "total": 40}}, "3 of 40"),
        ({"values": ROWS, "isLast": False}, "3, and there may be more"),
    ],
)
def test_the_ways_services_say_it(answer: dict[str, Any], words: str) -> None:
    told = with_extent(answer)
    extent = part_of(told)
    assert extent is not None and extent.words() == words
    assert {name: told[name] for name in answer} == answer and next(iter(told)) == "truncated"


@pytest.mark.parametrize(
    "answer",
    [
        {"files": ROWS},
        {"files": ROWS, "nextPageToken": ""},
        {"results": ROWS, "has_more": False, "next_cursor": None},
        {"total_count": 3, "items": ROWS},
        {"lines": ROWS, "total": 500, "currency": "EUR"},  # a sum of money
        {"text": "all of it"},
    ],
)
def test_everything_stays_as_it_came(answer: dict[str, Any]) -> None:
    assert with_extent(answer) == answer and "truncated" not in with_extent(answer)


class _OnePageOfMany(FakeMicrosoft):
    """Every list has another page."""

    def __init__(self) -> None:
        super().__init__()
        self.more = True

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        """One entry, and where the next ones are."""
        entry = {"id": "AB!1", "name": "a.txt", "subject": "Tea", "messageType": "message", "displayName": "Team"}
        following = {"@odata.nextLink": "https://graph.microsoft.com/v1.0/next"} if self.more else {}
        return httpx2.Response(200, json={"value": [entry], **following})


@pytest.fixture
def company() -> _OnePageOfMany:
    return _OnePageOfMany()


@pytest.fixture
async def client(company: _OnePageOfMany) -> AsyncIterator[ServiceClient]:
    def network(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "www.googleapis.com":
            return httpx2.Response(200, json={"items": [{}], **({"nextPageToken": "n"} if company.more else {})})
        return company(request)

    transport = httpx2.MockTransport(network)
    apps = {f"https://{host}": onedrive.build_app(a, file_text, transport) for a, host in onedrive.HOSTS.items()}
    apps |= {f"https://{host}": outlook.build_app(a, transport) for a, host in outlook.HOSTS.items()}
    apps |= {
        f"https://{teams.HOST}": teams.build_app(transport),
        f"https://{youtube.HOST}": youtube.build_app(transport),
    }
    running = LocalServers(apps)
    await running.start()
    yield ServiceClient(max_result_bytes=65536, mounts=running.mounts)
    await running.shutdown()


@pytest.mark.parametrize(
    ("connector", "tool", "arguments"),
    [
        ("onedrive", "search_files", {"query": "a"}),
        ("onedrive", "list_folder", {}),
        ("outlook", "search_mail", {}),
        ("outlook", "search_mail", {"query": "tea"}),
        ("outlook", "list_events", {"time_zone": "UTC"}),
        ("teams", "list_chats", {}),
        ("teams", "read_chat", {"chat_id": "AB!1"}),
        ("teams", "list_teams", {}),
        ("teams", "list_channels", {"team_id": "AB!1"}),
        ("youtube", "search", {"query": "tea"}),
        ("youtube", "list_my_playlists", {}),
        ("youtube", "list_subscriptions", {}),
    ],
)
async def test_pais_own_servers_pass_it_on(
    connector: str, tool: str, arguments: dict[str, Any], client: ServiceClient, company: _OnePageOfMany
) -> None:
    spec = CONNECTORS[connector]
    assert (await client.call(spec, tool, arguments, "token"))["truncated"] is True
    company.more = False
    assert (await client.call(spec, tool, arguments, "token"))["truncated"] is False
