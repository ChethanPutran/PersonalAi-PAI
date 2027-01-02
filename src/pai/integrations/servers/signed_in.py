"""What PAI's own MCP servers share: the caller signs in at the company, and the token is only passed on.

A server here never checks a token: the company behind it does, and nothing outside this process can reach the server.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from pydantic import AnyHttpUrl
from starlette.applications import Starlette


@dataclass(frozen=True, slots=True)
class Page:
    """One page of a list, as the company sent it."""

    items: list[dict[str, Any]]
    has_more: bool


class _PassOn:
    """Accepts any token."""

    async def verify_token(self, token: str) -> AccessToken | None:
        """The token as it came."""
        return AccessToken(token=token, client_id="pai", scopes=[])


def signed_in_server(name: str, host: str, issuer: str) -> MCPServer:
    """An empty server at ``https://<host>/mcp`` whose users sign in at ``issuer``."""
    return MCPServer(
        name,
        token_verifier=_PassOn(),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(issuer),
            resource_server_url=AnyHttpUrl(f"https://{host}/mcp"),
            validate_token_resource=False,  # the companies do not say what a token was issued for
        ),
    )


def as_app(server: MCPServer, host: str) -> Starlette:
    """The server as a web application for ``LocalServers``."""
    return server.streamable_http_app(host=host, stateless_http=True, json_response=True)


def callers_token() -> str | None:
    """The token of the request that is being answered."""
    token = get_access_token()
    return token.token if token is not None else None
