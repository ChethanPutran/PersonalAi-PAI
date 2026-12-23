"""An MCP server over the YouTube Data API v3: Google offers none of its own.

It imports nothing else from PAI. The caller signs in at Google; its access token comes with each request, is passed on to
YouTube and is not kept. The API's facts used here (read 2026-12-23): 100 searches a day for the whole Google project,
10,000 units for everything else, 1 for reading and 50 for changing something, renewed at midnight Pacific Time.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AnyHttpUrl
from starlette.applications import Starlette

HOST = "youtube.pai.invalid"
ORIGIN = f"https://{HOST}"
API = "https://www.googleapis.com/youtube/v3/"
GOOGLE = "https://accounts.google.com"
TIMEOUT_SECONDS = 20.0
MAX_ITEMS = 50  # what one page of the API holds
MAX_DESCRIPTION_CHARS = 2000
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_PLAYLIST_ID = re.compile(r"[A-Za-z0-9_-]{2,64}")
_QUOTA_REASONS = frozenset({"quotaExceeded", "dailyLimitExceeded"})
_TEXTS: Mapping[int, str] = {
    HTTPStatus.UNAUTHORIZED: "YouTube did not accept the sign-in. Connect YouTube again.",
    HTTPStatus.FORBIDDEN: "YouTube does not allow this for this account.",
    HTTPStatus.NOT_FOUND: "YouTube does not know this video or playlist.",
    HTTPStatus.TOO_MANY_REQUESTS: "YouTube gets too many requests right now. Try again later.",
}


class _PassOn:
    """Accepts any token: YouTube itself checks it, and only this process can reach the server."""

    async def verify_token(self, token: str) -> AccessToken | None:
        """The token as it came."""
        return AccessToken(token=token, client_id="pai", scopes=[])


class YouTubeApi:
    """The few calls of the Data API that the tools need."""

    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport  # tests answer without a network

    async def get(self, resource: str, part: str, **params: Any) -> list[dict[str, Any]]:
        """The items of a list call."""
        found = await self._send("GET", resource, {"part": part, **params}, None)
        items = found.get("items")
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    async def add(self, resource: str, body: dict[str, Any]) -> dict[str, Any]:
        """Create something; every part of ``body`` is sent and returned."""
        return await self._send("POST", resource, {"part": ",".join(body)}, body)

    async def _send(
        self, method: str, resource: str, params: dict[str, Any], body: dict[str, Any] | None
    ) -> dict[str, Any]:
        token = get_access_token()
        if token is None:  # the web layer refused it already
            raise ToolError(_TEXTS[HTTPStatus.UNAUTHORIZED])
        headers = {"Authorization": f"Bearer {token.token}"}
        try:
            async with httpx2.AsyncClient(transport=self._transport, timeout=TIMEOUT_SECONDS) as http:
                answer = await http.request(method, API + resource, params=params, json=body, headers=headers)
            found = answer.json()
        except (httpx2.HTTPError, ValueError) as err:
            raise ToolError("YouTube cannot be reached right now.") from err
        if not isinstance(found, dict):
            raise ToolError("YouTube sent an answer PAI cannot read.")
        if answer.is_error:
            raise ToolError(_problem(answer.status_code, found))
        return found


def _problem(status: int, answer: dict[str, Any]) -> str:
    error = answer.get("error")
    errors = error.get("errors") if isinstance(error, dict) else None
    reasons = {e.get("reason") for e in errors if isinstance(e, dict)} if isinstance(errors, list) else set()
    if reasons & _QUOTA_REASONS:
        return "The day's allowance at YouTube is used up. It renews at midnight Pacific Time."
    return _TEXTS.get(status, f"YouTube could not do this (error {status}).")


def _video_id(value: str) -> str:
    """The id of a video, also from an address (``watch?v=``, ``youtu.be/``, ``shorts/``)."""
    parts = urlsplit(value.strip())
    candidate = parse_qs(parts.query).get("v", [""])[0] or parts.path.rstrip("/").rsplit("/", 1)[-1]
    if not _VIDEO_ID.fullmatch(candidate):
        raise ToolError("That is not the id or address of a YouTube video.")
    return candidate


def _playlist_id(value: str) -> str:
    """The id of a playlist, also from its address (``?list=``)."""
    parts = urlsplit(value.strip())
    candidate = parse_qs(parts.query).get("list", [""])[0] or parts.path
    if not _PLAYLIST_ID.fullmatch(candidate):
        raise ToolError("That is not the id or address of a YouTube playlist.")
    return candidate


def _count(limit: int) -> int:
    return max(1, min(limit, MAX_ITEMS))


def _part(item: dict[str, Any], name: str) -> dict[str, Any]:
    value = item.get(name)
    return value if isinstance(value, dict) else {}


def _watch(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _playlist(item: dict[str, Any]) -> dict[str, Any]:
    about = _part(item, "snippet")
    return {
        "playlist_id": item.get("id"),
        "title": about.get("title"),
        "videos": _part(item, "contentDetails").get("itemCount"),
        "visibility": _part(item, "status").get("privacyStatus"),
        "url": f"https://www.youtube.com/playlist?list={item.get('id')}",
    }


def build_server(api: YouTubeApi) -> MCPServer:
    """The server and its tools. PAI's words for them are in ``connectors/youtube.yaml``."""
    server = MCPServer(
        "youtube",
        token_verifier=_PassOn(),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(GOOGLE),
            resource_server_url=AnyHttpUrl(f"{ORIGIN}/mcp"),
            validate_token_resource=False,  # Google does not say what a token was issued for
        ),
    )

    @server.tool()
    async def get_account() -> dict[str, Any]:
        items = await api.get("channels", "snippet", mine="true")
        return {"name": _part(items[0], "snippet").get("title") if items else None}

    @server.tool()
    async def search(query: str, limit: int = 10, newest_first: bool = False) -> dict[str, Any]:
        order = "date" if newest_first else "relevance"
        items = await api.get("search", "snippet", q=query, type="video", order=order, maxResults=_count(limit))
        videos = []
        for item in items:
            about, video = _part(item, "snippet"), str(_part(item, "id").get("videoId"))
            videos.append(
                {
                    "video_id": video,
                    "title": about.get("title"),
                    "channel": about.get("channelTitle"),
                    "published": about.get("publishedAt"),
                    "description": about.get("description"),
                    "url": _watch(video),
                }
            )
        return {"videos": videos}

    @server.tool()
    async def get_video(video_id: str) -> dict[str, Any]:
        wanted = _video_id(video_id)
        items = await api.get("videos", "snippet,contentDetails,statistics", id=wanted)
        if not items:
            raise ToolError(_TEXTS[HTTPStatus.NOT_FOUND])
        about, numbers = _part(items[0], "snippet"), _part(items[0], "statistics")
        return {
            "video_id": wanted,
            "title": about.get("title"),
            "channel": about.get("channelTitle"),
            "published": about.get("publishedAt"),
            "duration": _part(items[0], "contentDetails").get("duration"),
            "views": numbers.get("viewCount"),
            "likes": numbers.get("likeCount"),
            "description": str(about.get("description") or "")[:MAX_DESCRIPTION_CHARS],
            "url": _watch(wanted),
        }

    @server.tool()
    async def list_my_playlists(limit: int = 25) -> dict[str, Any]:
        items = await api.get("playlists", "snippet,contentDetails,status", mine="true", maxResults=_count(limit))
        return {"playlists": [_playlist(item) for item in items]}

    @server.tool()
    async def get_playlist(playlist_id: str) -> dict[str, Any]:
        items = await api.get("playlists", "snippet,contentDetails,status", id=_playlist_id(playlist_id))
        if not items:
            raise ToolError(_TEXTS[HTTPStatus.NOT_FOUND])
        return _playlist(items[0])

    @server.tool()
    async def list_playlist_items(playlist_id: str, limit: int = 25) -> dict[str, Any]:
        wanted = _playlist_id(playlist_id)
        items = await api.get("playlistItems", "snippet", playlistId=wanted, maxResults=_count(limit))
        videos = []
        for item in items:
            about = _part(item, "snippet")
            video = str(_part(about, "resourceId").get("videoId"))
            channel = about.get("videoOwnerChannelTitle")
            videos.append({"video_id": video, "title": about.get("title"), "channel": channel, "url": _watch(video)})
        return {"videos": videos}

    @server.tool()
    async def list_subscriptions(limit: int = 25) -> dict[str, Any]:
        items = await api.get("subscriptions", "snippet", mine="true", order="alphabetical", maxResults=_count(limit))
        channels = []
        for item in items:
            about = _part(item, "snippet")
            channel = _part(about, "resourceId").get("channelId")
            url = f"https://www.youtube.com/channel/{channel}"
            channels.append({"channel_id": channel, "title": about.get("title"), "url": url})
        return {"channels": channels}

    @server.tool()
    async def create_playlist(title: str, description: str = "") -> dict[str, Any]:
        """Always private: making one public is a thing the user does at YouTube."""
        about = {"title": title, "description": description}
        return _playlist(await api.add("playlists", {"snippet": about, "status": {"privacyStatus": "private"}}))

    @server.tool()
    async def add_to_playlist(playlist_id: str, video_id: str) -> dict[str, Any]:
        playlist, video = _playlist_id(playlist_id), _video_id(video_id)
        target = {"playlistId": playlist, "resourceId": {"kind": "youtube#video", "videoId": video}}
        added = await api.add("playlistItems", {"snippet": target})
        return {"added": _part(added, "snippet").get("title"), "playlist_id": playlist, "video_id": video}

    return server


def build_app(transport: httpx2.AsyncBaseTransport | None = None) -> Starlette:
    """The server as a web application for ``LocalServers``."""
    server = build_server(YouTubeApi(transport))
    return server.streamable_http_app(host=HOST, stateless_http=True, json_response=True)
