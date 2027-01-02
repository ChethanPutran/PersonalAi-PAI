"""An MCP server for Microsoft Teams over Microsoft Graph. Microsoft allows this for work and school accounts only.

Left out on purpose: reading the messages of a channel (an administrator must allow it for the whole organisation) and
starting a chat with somebody new.
"""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Any

import httpx2
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.applications import Starlette

from pai.integrations.servers.graph import GraphApi, MicrosoftSignIn, account, count, part, parts, path_id
from pai.integrations.servers.signed_in import as_app, signed_in_server

HOST = "teams.pai.invalid"
MAX_ENTRIES = 50  # Microsoft gives no more at once
_BREAKS = {"br", "p", "div", "li", "tr"}


class _PlainText(HTMLParser):
    """The words of a message, which Teams keeps as HTML."""

    def __init__(self) -> None:
        super().__init__()
        self.words: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """A new line, or the sign an emoji stands for."""
        if tag in _BREAKS:
            self.words.append("\n")
        elif tag == "emoji":
            self.words.append(dict(attrs).get("alt") or "")

    def handle_data(self, data: str) -> None:
        """The text itself."""
        self.words.append(data)


def _text(body: dict[str, Any]) -> str:
    content = str(body.get("content") or "")
    if body.get("contentType") != "html":
        return content
    reader = _PlainText()
    reader.feed(content)
    reader.close()
    lines = (" ".join(line.split()) for line in "".join(reader.words).splitlines())
    return "\n".join(line for line in lines if line)


def _chat(item: dict[str, Any]) -> dict[str, Any]:
    last = part(item, "lastMessagePreview")
    people = (person.get("displayName") or person.get("email") for person in parts(item, "members"))
    return {
        "chat_id": item.get("id"),
        "topic": item.get("topic"),
        "kind": item.get("chatType"),
        "people": ", ".join(str(person) for person in people if person),
        "last_message": _text(part(last, "body"))[:200],
        "last_message_at": last.get("createdDateTime"),
    }


def _sender(item: dict[str, Any]) -> str | None:
    sender = part(item, "from")
    return part(sender, "user").get("displayName") or part(sender, "application").get("displayName")


def _message(text: str) -> dict[str, Any]:
    if not text.strip():
        raise ToolError("Say what to write.")
    return {"body": {"contentType": "text", "content": text}}


def _add_chat_tools(server: MCPServer, api: GraphApi) -> None:
    @server.tool()
    async def list_chats(words: str = "", limit: int = 20) -> dict[str, Any]:
        page = await api.page(
            "/me/chats",
            expand="members,lastMessagePreview",
            orderby="lastMessagePreview/createdDateTime desc",
            top=MAX_ENTRIES if words else count(limit, MAX_ENTRIES),
        )
        chats = [_chat(item) for item in page.items]
        wanted = words.lower().split()
        found = [chat for chat in chats if all(word in f"{chat['topic']} {chat['people']}".lower() for word in wanted)]
        most = count(limit, MAX_ENTRIES)
        return {"truncated": page.has_more or len(found) > most, "chats": found[:most]}

    @server.tool()
    async def get_chat(chat_id: str) -> dict[str, Any]:
        chat = _chat(await api.get(f"/me/chats/{path_id(chat_id)}", expand="members"))
        return {name: chat[name] for name in ("chat_id", "topic", "kind", "people")}

    @server.tool()
    async def read_chat(chat_id: str, limit: int = 20) -> dict[str, Any]:
        path = f"/me/chats/{path_id(chat_id)}/messages"
        page = await api.page(path, top=count(limit, MAX_ENTRIES), orderby="createdDateTime desc")
        messages = [
            {"sender": _sender(item), "sent": item.get("createdDateTime"), "text": _text(part(item, "body"))}
            for item in page.items
            if item.get("messageType") == "message" and not item.get("deletedDateTime")
        ]
        return {"truncated": page.has_more, "messages": messages}

    @server.tool()
    async def send_to_chat(chat_id: str, text: str) -> dict[str, Any]:
        await api.post(f"/chats/{path_id(chat_id)}/messages", _message(text))
        return {"sent": True}


def _add_channel_tools(server: MCPServer, api: GraphApi) -> None:
    @server.tool()
    async def list_teams() -> dict[str, Any]:
        teams = await api.page("/me/joinedTeams")
        return {
            "truncated": teams.has_more,
            "teams": [
                {"team_id": team.get("id"), "name": team.get("displayName"), "description": team.get("description")}
                for team in teams.items
                if not team.get("isArchived")
            ]
        }

    @server.tool()
    async def list_channels(team_id: str) -> dict[str, Any]:
        # Without select Microsoft also looks up each channel's mail address, which is slow.
        fields = "id,displayName,description,membershipType"
        channels = await api.page(f"/teams/{path_id(team_id)}/channels", select=fields)
        return {
            "truncated": channels.has_more,
            "channels": [
                {
                    "channel_id": channel.get("id"),
                    "name": channel.get("displayName"),
                    "description": channel.get("description"),
                    "kind": channel.get("membershipType"),
                }
                for channel in channels.items
            ]
        }

    @server.tool()
    async def get_channel(team_id: str, channel_id: str) -> dict[str, Any]:
        path = f"/teams/{path_id(team_id)}"
        team = await api.get(path, select="displayName")
        channel = await api.get(f"{path}/channels/{path_id(channel_id)}", select="displayName,description")
        return {
            "team": team.get("displayName"),
            "channel": channel.get("displayName"),
            "description": channel.get("description"),
        }

    @server.tool()
    async def post_to_channel(team_id: str, channel_id: str, text: str) -> dict[str, Any]:
        await api.post(f"/teams/{path_id(team_id)}/channels/{path_id(channel_id)}/messages", _message(text))
        return {"sent": True}


def build_app(transport: httpx2.AsyncBaseTransport | None = None) -> Starlette:
    """The server. PAI's words for its tools are in ``connectors/teams.yaml``."""
    api = GraphApi(transport)
    server = signed_in_server("teams", HOST, MicrosoftSignIn.WORK)

    @server.tool()
    async def get_account() -> dict[str, Any]:
        return await account(api)

    _add_chat_tools(server, api)
    _add_channel_tools(server, api)
    return as_app(server, HOST)
