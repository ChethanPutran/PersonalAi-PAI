"""PAI's own Outlook server: signed in at (a pretend) Microsoft, asked through the ordinary service client."""

from __future__ import annotations

import ast
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx2
import pytest
import pytest_asyncio
from mcp.client.oauth import InMemoryOAuthStore

from pai.common.enums.integrations import SignInClient
from pai.integrations import servers
from pai.integrations.catalog import ConnectorSpec, load_connectors
from pai.integrations.client import CallProblem, ServiceCallError, ServiceClient
from pai.integrations.oauth import ClientKeys, build_oauth_app
from pai.integrations.servers import outlook
from pai.integrations.servers.graph import MicrosoftSignIn
from pai.integrations.servers.local import LocalServers
from pai.integrations.tools import offered_tools

ADDRESS = "http://localhost:8000/api/v1"
KEYS = dict.fromkeys((SignInClient.MICROSOFT, SignInClient.MICROSOFT_WORK), ClientKeys("id", "secret"))
CONNECTORS = load_connectors(Path(__file__).parents[2] / "connectors")
MAIL_ID = "AAMkAGI2=/x"
DANA = {"emailAddress": {"name": "Dana", "address": "dana@example.com"}}
MAIL = {
    **{"id": MAIL_ID, "subject": "Invoice", "from": DANA, "toRecipients": [DANA], "isRead": False},
    **{"hasAttachments": True, "bodyPreview": "Please", "body": {"contentType": "text", "content": "Please pay"}},
}
EVENT = {
    **{"id": "EV1", "subject": "Dentist", "start": {"dateTime": "2026-04-30T10:00:00", "timeZone": "Europe/Zurich"}},
    **{"end": {"dateTime": "2026-04-30T11:00:00"}, "attendees": [DANA], "location": {"displayName": "Main St"}},
}


class Microsoft:
    """Microsoft's sign-in and Graph, as far as they are used, and what they were sent."""

    def __init__(self) -> None:
        self.asked: list[httpx2.Request] = []
        self.tokens: list[dict[str, list[str]]] = []
        self.refuse: int | None = None

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        assert not str(url.host).endswith(".pai.invalid"), "that must never leave the process"
        if url.host == "login.microsoftonline.com":
            return self.sign_in(request)
        assert url.host == "graph.microsoft.com", url
        self.asked.append(request)
        if self.refuse:
            return httpx2.Response(self.refuse, json={"error": {"code": "x", "message": "secret details"}})
        return self.answer(request)

    def sign_in(self, request: httpx2.Request) -> httpx2.Response:
        """As the real one on 2026-12-23: only this one metadata address, no word on PKCE, a placeholder as issuer."""
        tenant, _, rest = request.url.path.strip("/").partition("/")
        if rest == "v2.0/.well-known/openid-configuration":
            base = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0"
            issuer = tenant if tenant != "organizations" else "{tenantid}"
            about: dict[str, Any] = {"issuer": f"https://login.microsoftonline.com/{issuer}/v2.0"}
            about.update(authorization_endpoint=f"{base}/authorize", token_endpoint=f"{base}/token")
            return httpx2.Response(200, json={**about, "response_types_supported": ["code"]})
        if rest == "oauth2/v2.0/token":
            self.tokens.append(parse_qs(request.content.decode()))
            token = {"access_token": "eyJ.token", "token_type": "Bearer", "expires_in": 3600, "refresh_token": "r"}
            return httpx2.Response(200, json={**token, "scope": "Mail.ReadWrite Mail.Send User.Read"})
        return httpx2.Response(404)

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path.removeprefix("/v1.0/me")
        if request.method == "DELETE":
            return httpx2.Response(204)
        if path.endswith(("/sendMail", "/reply", "/forward", "/accept")):
            return httpx2.Response(202)
        if path == "":
            return httpx2.Response(200, json={"displayName": "Ana", "mail": None, "userPrincipalName": "ana@live.com"})
        if path.endswith("/attachments"):
            return httpx2.Response(200, json={"value": [{"name": "invoice.pdf", "size": 9}]})
        if request.method == "GET" and path.endswith("/messages"):
            return httpx2.Response(200, json={"value": [MAIL, {**MAIL, "id": "2", "isRead": True}]})
        if path == "/calendarView":
            return httpx2.Response(200, json={"value": [EVENT, {**EVENT, "subject": "Lunch"}]})
        return httpx2.Response(200, json=EVENT if path.startswith("/events") else MAIL)

    @property
    def sent(self) -> dict[str, Any]:
        """The body of the last request."""
        return json.loads(self.asked[-1].content)


@pytest.fixture
def microsoft() -> Microsoft:
    return Microsoft()


@pytest_asyncio.fixture
async def local(microsoft: Microsoft) -> AsyncIterator[LocalServers]:
    network = httpx2.MockTransport(microsoft)
    apps = {f"https://{host}": outlook.build_app(account, network) for account, host in outlook.HOSTS.items()}
    running = LocalServers(apps)
    await running.start()
    yield running
    await running.shutdown()


@pytest.fixture
def client(local: LocalServers) -> ServiceClient:
    return ServiceClient(max_result_bytes=65536, mounts=local.mounts)


@pytest.fixture
def spec() -> ConnectorSpec:
    return CONNECTORS["outlook"]


@pytest.mark.parametrize("connector", ["outlook", "outlook_work"])
async def test_the_connector_file_fits_the_server(connector: str, client: ServiceClient) -> None:
    spec = CONNECTORS[connector]
    offered = offered_tools(spec, await client.list_tools(spec, "token"))
    assert set(offered) == set(spec.tools)
    for name, rule in spec.tools.items():
        assert set(offered[name]["properties"]) == set(rule.parameters), name


@pytest.mark.parametrize(
    ("connector", "issuer"), [("outlook", MicrosoftSignIn.PERSONAL), ("outlook_work", MicrosoftSignIn.WORK)]
)
async def test_each_kind_of_account_signs_in_at_its_own_address(
    connector: str, issuer: MicrosoftSignIn, client: ServiceClient, local: LocalServers, microsoft: Microsoft
) -> None:
    spec, network = CONNECTORS[connector], httpx2.MockTransport(microsoft)
    app = build_oauth_app(
        {connector: spec}, InMemoryOAuthStore(), ADDRESS, KEYS, transport=network, mounts=local.mounts
    )
    auth = app.auth(spec.url, user_id="ana")
    request = await auth.start_authorization(session_id="browser")
    sent = parse_qs(urlsplit(request.url).query)
    assert request.url.startswith(issuer.removesuffix("v2.0") + "oauth2/v2.0/authorize?")
    assert sent["prompt"] == ["select_account"] and sent["code_challenge_method"] == ["S256"]
    assert "offline_access" in sent["scope"][0].split()
    assert "resource" not in sent and "pai.invalid" not in request.url, "an address only PAI knows"

    back = f"{sent['redirect_uri'][0]}?code=c&state={sent['state'][0]}"
    await app.finish_authorization(back, user_id="ana", session_id="browser")
    assert "resource" not in microsoft.tokens[0] and microsoft.tokens[0]["code_verifier"]
    assert (await client.call(spec, "get_account", {}, auth))["address"] == "ana@live.com"
    assert microsoft.asked[-1].headers["authorization"] == "Bearer eyJ.token"


async def test_finding_and_reading_mail(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    latest = await client.call(spec, "search_mail", {"unread_only": True, "limit": 500}, "token")
    asked = microsoft.asked[-1].url
    assert asked.path.endswith("/me/mailFolders/inbox/messages") and asked.params["$top"] == "50"
    assert asked.params["$filter"] == "receivedDateTime ge 1970-01-01T00:00:00Z and isRead eq false"
    assert latest["mails"][0]["sender"] == "Dana <dana@example.com>"

    found = await client.call(spec, "search_mail", {"query": 'from:dana "big deal"', "unread_only": True}, "token")
    asked = microsoft.asked[-1].url
    assert asked.params["$search"] == '"from:dana  big deal"' and "$filter" not in asked.params
    assert [mail["message_id"] for mail in found["mails"]] == [MAIL_ID], "the read one is left out"

    mail = await client.call(spec, "get_mail", {"message_id": MAIL_ID}, "token")
    assert (mail["text"], mail["attachments"]) == ("Please pay", [{"name": "invoice.pdf", "size": 9}])
    reading = microsoft.asked[-2]
    assert reading.headers["prefer"] == 'outlook.body-content-type="text"'
    assert "AAMkAGI2%3D%2Fx" in reading.url.raw_path.decode(), "a / in an id does not lead elsewhere"


async def test_writing_mail(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    new = {"to": ["dana@example.com"], "subject": "Hi", "body": "One\nTwo"}
    draft = await client.call(spec, "create_draft", new, "token")
    assert draft["sent"] is False and microsoft.asked[-1].url.path.endswith("/me/messages")
    assert microsoft.sent["body"] == {"contentType": "text", "content": "One\nTwo"}

    assert (await client.call(spec, "send_mail", {**new, "bcc": ["b@example.com"]}, "token"))["sent"] is True
    message = microsoft.sent["message"]
    assert message["bccRecipients"] == [{"emailAddress": {"address": "b@example.com"}}]

    for tool, action in (("reply", "reply"), ("draft_reply", "createReply")):
        await client.call(spec, tool, {"message_id": MAIL_ID, "body": "Yes"}, "token")
        assert unquote(microsoft.asked[-1].url.path).endswith(f"{MAIL_ID}/{action}")
        assert microsoft.sent == {"message": {"body": {"contentType": "text", "content": "Yes"}}}

    await client.call(spec, "forward", {"message_id": MAIL_ID, "to": new["to"], "comment": "See\nbelow"}, "token")
    assert microsoft.sent["comment"] == "See below" and "message" not in microsoft.sent
    await client.call(spec, "trash_mail", {"message_id": MAIL_ID}, "token")
    assert microsoft.sent == {"destinationId": "deleteditems"}


async def test_the_calendar(spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft) -> None:
    day = {"time_zone": "Europe/Zurich", "start": "2026-04-30T00:00:00", "end": "2026-05-01T00:00:00"}
    found = await client.call(spec, "list_events", {**day, "words": "dent"}, "token")
    assert [event["title"] for event in found["events"]] == ["Dentist"]
    asked = microsoft.asked[-1]
    assert asked.url.params["startDateTime"] == "2026-04-30T00:00:00+02:00", "a local time, summer time included"
    assert asked.headers["prefer"] == 'outlook.timezone="Europe/Zurich"'
    assert (await client.call(spec, "get_event", {"event_id": "EV1"}, "token"))["guests"] == ["Dana <dana@example.com>"]

    times = {"time_zone": "Europe/Zurich", "start": "2026-04-30T08:00:00Z", "end": "2026-04-30T11:00:00"}
    await client.call(spec, "create_event", {"title": "Dentist", **times}, "token")
    assert microsoft.sent["start"] == {"dateTime": "2026-04-30T10:00:00", "timeZone": "Europe/Zurich"}
    assert microsoft.sent["attendees"] == []
    await client.call(spec, "create_event", {"title": "Trip", **day, "all_day": True}, "token")
    assert microsoft.sent["isAllDay"] is True and microsoft.sent["end"]["dateTime"] == "2026-05-01T00:00:00"
    guests = {"title": "Lunch", **times, "guests": ["dana@example.com"]}
    await client.call(spec, "create_event_with_guests", guests, "token")
    assert microsoft.sent["attendees"][0]["emailAddress"]["address"] == "dana@example.com"

    await client.call(spec, "update_event", {"event_id": "EV1", "location": "Room 2"}, "token")
    assert microsoft.asked[-1].method == "PATCH" and microsoft.sent == {"location": {"displayName": "Room 2"}}
    await client.call(spec, "respond_to_event", {"event_id": "EV1", "answer": "accepted"}, "token")
    assert microsoft.asked[-1].url.path.endswith("/events/EV1/accept") and microsoft.sent["sendResponse"] is True
    assert await client.call(spec, "delete_event", {"event_id": "EV1"}, "token") == {"deleted": True}


@pytest.mark.parametrize(
    ("tool", "arguments", "text"),
    [
        ("get_mail", {"message_id": "../users"}, "not an id"),
        ("send_mail", {"to": ["Dana"], "subject": "a", "body": "b"}, "not a mail address"),
        ("send_mail", {"to": [], "subject": "a", "body": "b"}, "somebody"),
        ("list_events", {"time_zone": "Mars/Base"}, "not a time zone"),
        ("list_events", {"time_zone": "UTC", "start": "tomorrow"}, "not a time"),
        ("update_event", {"event_id": "EV1"}, "what to change"),
        ("update_event", {"event_id": "EV1", "start": "2026-04-30T10:00:00"}, "new end"),
        (
            "create_event_with_guests",
            {"title": "a", "start": "x", "end": "x", "time_zone": "UTC", "guests": []},
            "whom",
        ),
        (
            "create_event",
            {"title": "a", "start": "2026-04-30T10:00:00", "end": "2026-04-30T09:00:00", "time_zone": "UTC"},
            "after the start",
        ),
    ],
)
async def test_what_makes_no_sense_never_reaches_microsoft(
    tool: str, arguments: dict[str, Any], text: str, spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft
) -> None:
    with pytest.raises(ServiceCallError, match=text):
        await client.call(spec, tool, arguments, "token")
    assert not microsoft.asked


@pytest.mark.parametrize(
    ("status", "text"),
    [(401, "Connect it again"), (403, "administrator"), (404, "moved or deleted"), (500, "error 500")],
)
async def test_a_refusal_is_told_in_plain_words(
    status: int, text: str, spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft
) -> None:
    microsoft.refuse = status
    with pytest.raises(ServiceCallError, match=text) as refused:
        await client.call(spec, "get_account", {}, "token")
    assert "secret details" not in str(refused.value)


async def test_without_a_sign_in_nothing_is_answered(
    spec: ConnectorSpec, client: ServiceClient, microsoft: Microsoft
) -> None:
    with pytest.raises(ServiceCallError) as refused:
        await client.call(spec, "search_mail", {}, None)
    assert refused.value.problem is CallProblem.AUTH and not microsoft.asked


def test_the_own_servers_import_nothing_else_from_pai() -> None:
    """So they can move out of the backend one day."""
    for path in Path(servers.__file__).parent.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
        names += [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
        others = [name for name in names if name.split(".")[0] == "pai"]
        assert all(name.startswith("pai.integrations.servers") for name in others), path.name
