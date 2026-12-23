"""PAI's own YouTube server: signed in at (a pretend) Google, asked through the ordinary service client."""

from __future__ import annotations

import ast
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
import pytest_asyncio
from mcp.client.oauth import InMemoryOAuthStore, OAuthApp

from pai.common.enums.integrations import SignInClient
from pai.integrations.catalog import ConnectorSpec, load_connectors
from pai.integrations.client import CallProblem, ServiceCallError, ServiceClient
from pai.integrations.oauth import ClientKeys, build_oauth_app
from pai.integrations.servers import youtube
from pai.integrations.servers.local import LocalServers
from pai.integrations.tools import offered_tools

ADDRESS = "http://localhost:8000/api/v1"
KEYS = {SignInClient.GOOGLE: ClientKeys("id", "secret")}
VIDEO = "dQw4w9WgXcQ"
SNIPPET = {"title": "A song", "channelTitle": "Rick", "publishedAt": "2009-10-25T06:57:33Z", "description": "x" * 3000}


class Google:
    """Google's sign-in and the YouTube API, as far as they are used, and what they were sent."""

    def __init__(self) -> None:
        self.asked: list[httpx2.Request] = []
        self.tokens: list[dict[str, list[str]]] = []
        self.refuse: tuple[int, str] | None = None  # the status and reason of every answer

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        url = request.url
        assert not str(url.host).endswith(".pai.invalid"), "that must never leave the process"
        if url.path.startswith("/.well-known/") and url.host == "accounts.google.com":
            about = {"issuer": youtube.GOOGLE, "response_types_supported": ["code"]}
            about["authorization_endpoint"] = f"{youtube.GOOGLE}/o/oauth2/v2/auth"
            about["token_endpoint"] = "https://oauth2.googleapis.com/token"
            about["code_challenge_methods_supported"] = ["S256"]
            return httpx2.Response(200, json=about)
        if url.host == "oauth2.googleapis.com":
            self.tokens.append(parse_qs(request.content.decode()))
            token = {"access_token": "ya29.token", "token_type": "Bearer", "expires_in": 3600, "refresh_token": "r"}
            return httpx2.Response(200, json=token)
        assert url.host == "www.googleapis.com", url
        self.asked.append(request)
        if self.refuse:
            status, reason = self.refuse
            return httpx2.Response(status, json={"error": {"code": status, "errors": [{"reason": reason}]}})
        return httpx2.Response(200, json=self.answer(request))

    def answer(self, request: httpx2.Request) -> dict[str, Any]:
        resource = request.url.path.rsplit("/", 1)[-1]
        if request.method == "POST":
            return {"id": "PLnew", **json.loads(request.content)}
        item: dict[str, Any] = {"id": "PL1", "snippet": SNIPPET, "status": {"privacyStatus": "public"}}
        item["contentDetails"] = {"itemCount": 3, "duration": "PT3M33S"}
        item["statistics"] = {"viewCount": "9"}
        if resource == "search":
            item["id"] = {"videoId": VIDEO}
        if resource in ("playlistItems", "subscriptions"):
            item["snippet"] = {**SNIPPET, "resourceId": {"videoId": VIDEO, "channelId": "UC1"}}
        return {"items": [item]}


@pytest.fixture
def google() -> Google:
    return Google()


@pytest.fixture
def spec() -> ConnectorSpec:
    return load_connectors(Path(__file__).parents[2] / "connectors")["youtube"]


@pytest_asyncio.fixture
async def servers(google: Google) -> AsyncIterator[LocalServers]:
    local = LocalServers({youtube.ORIGIN: youtube.build_app(httpx2.MockTransport(google))})
    await local.start()
    yield local
    await local.shutdown()


@pytest.fixture
def client(servers: LocalServers) -> ServiceClient:
    return ServiceClient(max_result_bytes=65536, mounts=servers.mounts)


@pytest.fixture
def signing_in(spec: ConnectorSpec, servers: LocalServers, google: Google) -> OAuthApp:
    network = httpx2.MockTransport(google)
    return build_oauth_app(
        {"youtube": spec}, InMemoryOAuthStore(), ADDRESS, KEYS, transport=network, mounts=servers.mounts
    )


async def test_the_connector_file_fits_the_server(spec: ConnectorSpec, client: ServiceClient) -> None:
    offered = offered_tools(spec, await client.list_tools(spec, "token"))
    assert set(offered) == set(spec.tools)
    for name, rule in spec.tools.items():
        assert set(offered[name]["properties"]) == set(rule.parameters), name


async def test_signing_in_is_googles_and_the_token_reaches_youtube(
    spec: ConnectorSpec, client: ServiceClient, signing_in: OAuthApp, google: Google
) -> None:
    auth = signing_in.auth(spec.url, user_id="ana")
    request = await auth.start_authorization(session_id="browser")
    sent = parse_qs(urlsplit(request.url).query)
    assert request.url.startswith(f"{youtube.GOOGLE}/o/oauth2/v2/auth?")
    assert (sent["access_type"], sent["scope"]) == (["offline"], ["https://www.googleapis.com/auth/youtube"])
    assert "resource" not in sent and "pai.invalid" not in request.url, "an address only PAI knows"

    back = f"{sent['redirect_uri'][0]}?code=c&state={sent['state'][0]}&iss={youtube.GOOGLE}"
    await signing_in.finish_authorization(back, user_id="ana", session_id="browser")
    assert "resource" not in google.tokens[0]
    assert await client.call(spec, "get_account", {}, auth) == {"name": "A song"}
    assert google.asked[-1].headers["authorization"] == "Bearer ya29.token"


async def test_without_a_sign_in_nothing_is_answered(
    spec: ConnectorSpec, client: ServiceClient, google: Google
) -> None:
    with pytest.raises(ServiceCallError) as refused:
        await client.call(spec, "list_my_playlists", {}, None)
    assert refused.value.problem is CallProblem.AUTH and not google.asked


async def test_the_reading_tools(spec: ConnectorSpec, client: ServiceClient, google: Google) -> None:
    async def ask(tool: str, **arguments: Any) -> dict[str, Any]:
        return await client.call(spec, tool, arguments, "token")

    (found,) = (await ask("search", query="a song", limit=500, newest_first=True))["videos"]
    assert (found["video_id"], found["url"]) == (VIDEO, f"https://www.youtube.com/watch?v={VIDEO}")
    sent = google.asked[-1].url.params
    assert (sent["q"], sent["type"], sent["maxResults"], sent["order"]) == ("a song", "video", "50", "date")

    for address in (VIDEO, f"https://youtu.be/{VIDEO}?t=3", f"https://www.youtube.com/watch?v={VIDEO}&list=PL1"):
        video = await ask("get_video", video_id=address)
        assert (video["video_id"], video["duration"], video["views"]) == (VIDEO, "PT3M33S", "9")
        assert google.asked[-1].url.params["id"] == VIDEO and len(video["description"]) == 2000

    (mine,) = (await ask("list_my_playlists"))["playlists"]
    assert (mine["playlist_id"], mine["videos"], mine["visibility"]) == ("PL1", 3, "public")
    assert (await ask("get_playlist", playlist_id="https://www.youtube.com/playlist?list=PL1"))["title"] == "A song"
    assert (await ask("list_playlist_items", playlist_id="PL1"))["videos"][0]["video_id"] == VIDEO
    assert (await ask("list_subscriptions"))["channels"][0]["channel_id"] == "UC1"


async def test_the_changing_tools(spec: ConnectorSpec, client: ServiceClient, google: Google) -> None:
    made = await client.call(spec, "create_playlist", {"title": "Mine"}, "token")
    assert (made["playlist_id"], made["visibility"]) == ("PLnew", "private")
    assert google.asked[-1].url.params["part"] == "snippet,status"
    await client.call(spec, "add_to_playlist", {"playlist_id": "PL1", "video_id": f"https://youtu.be/{VIDEO}"}, "token")
    assert json.loads(google.asked[-1].content) == {
        "snippet": {"playlistId": "PL1", "resourceId": {"kind": "youtube#video", "videoId": VIDEO}}
    }


@pytest.mark.parametrize(
    ("refusal", "text"),
    [
        ((403, "quotaExceeded"), "allowance"),
        ((403, "forbidden"), "does not allow"),
        ((401, "authError"), "Connect YouTube again"),
        ((500, "backendError"), "error 500"),
    ],
)
async def test_a_refusal_is_told_in_plain_words(
    refusal: tuple[int, str], text: str, spec: ConnectorSpec, client: ServiceClient, google: Google
) -> None:
    google.refuse = refusal
    with pytest.raises(ServiceCallError, match=text):
        await client.call(spec, "get_account", {}, "token")


async def test_what_is_no_id_never_reaches_youtube(spec: ConnectorSpec, client: ServiceClient, google: Google) -> None:
    for tool, arguments in (("get_video", {"video_id": "the red one"}), ("get_playlist", {"playlist_id": "a b"})):
        with pytest.raises(ServiceCallError, match="not the id"):
            await client.call(spec, tool, arguments, "token")
    assert not google.asked


async def test_the_servers_stop_quickly_and_a_failed_start_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    begun = time.monotonic()
    local = LocalServers({youtube.ORIGIN: youtube.build_app()})
    await local.shutdown()  # never started
    await local.start()
    await local.shutdown()
    assert time.monotonic() - begun < 2
    broken = youtube.build_app()

    def fail(app: object) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(broken.router, "lifespan_context", fail)
    with pytest.raises(RuntimeError):
        await LocalServers({youtube.ORIGIN: broken}).start()


def test_the_server_imports_nothing_else_from_pai() -> None:
    """So it can move out of the backend one day."""
    tree = ast.parse(Path(youtube.__file__).read_text(encoding="utf-8"))
    names = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    names += [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
    assert not [name for name in names if name == "pai" or name.startswith("pai.")]
