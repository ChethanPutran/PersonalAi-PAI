"""Microsoft Graph, as far as PAI's own Microsoft servers need it: one signed-in user's own things.

Personal and work accounts sign in at two different places. The API behind them is the same.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

from pai.integrations.servers.signed_in import callers_token

API = "https://graph.microsoft.com/v1.0/me"
TIMEOUT_SECONDS = 25.0
_ID = re.compile(r"[A-Za-z0-9_=!+/-]{1,1024}")
_TEXTS: Mapping[int, str] = {
    HTTPStatus.UNAUTHORIZED: "Microsoft did not accept the sign-in. Connect it again.",
    HTTPStatus.FORBIDDEN: "Microsoft does not allow this for this account. At work an administrator may have to allow it.",
    HTTPStatus.NOT_FOUND: "Microsoft does not find this. It may have been moved or deleted.",
    HTTPStatus.TOO_MANY_REQUESTS: "Microsoft gets too many requests right now. Try again in a few minutes.",
}


class MicrosoftSignIn(StrEnum):
    """Where an account signs in; the value is the issuer."""

    #: The fixed id is the one Microsoft gives all personal accounts together.
    PERSONAL = "https://login.microsoftonline.com/9188040d-6c67-4c5b-b112-36a304b66dad/v2.0"
    WORK = "https://login.microsoftonline.com/organizations/v2.0"


class GraphApi:
    """Calls below ``/me`` with the token of the request that is being answered."""

    def __init__(self, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport  # tests answer without a network

    async def get(self, path: str, *, prefer: str | None = None, **params: Any) -> dict[str, Any]:
        """One thing. ``params`` are OData options without their ``$`` (``select``, ``top``) or plain ones."""
        return await self._send("GET", path, params=params, prefer=prefer)

    async def items(self, path: str, *, prefer: str | None = None, **params: Any) -> list[dict[str, Any]]:
        """The first page of a list."""
        found = (await self.get(path, prefer=prefer, **params)).get("value")
        return [item for item in found if isinstance(item, dict)] if isinstance(found, list) else []

    async def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """Create or do something; empty when Microsoft answers with nothing."""
        return await self._send("POST", path, body=body)

    async def patch(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """Change some fields of a thing."""
        return await self._send("PATCH", path, body=body)

    async def delete(self, path: str) -> None:
        """Delete a thing."""
        await self._send("DELETE", path)

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        prefer: str | None = None,
    ) -> dict[str, Any]:
        token = callers_token()
        if token is None:  # the web layer refused it already
            raise ToolError(_TEXTS[HTTPStatus.UNAUTHORIZED])
        headers = {"Authorization": f"Bearer {token}", **({"Prefer": prefer} if prefer else {})}
        options = {_ODATA.get(name, name): value for name, value in (params or {}).items()}
        try:
            async with httpx2.AsyncClient(transport=self._transport, timeout=TIMEOUT_SECONDS) as http:
                answer = await http.request(method, API + path, params=options, json=body, headers=headers)
        except httpx2.HTTPError as err:
            raise ToolError("Microsoft cannot be reached right now.") from err
        if answer.is_error:
            raise ToolError(
                _TEXTS.get(answer.status_code, f"Microsoft could not do this (error {answer.status_code}).")
            )
        if not answer.content:
            return {}
        try:
            found = answer.json()
        except ValueError as err:
            raise ToolError("Microsoft sent an answer PAI cannot read.") from err
        return found if isinstance(found, dict) else {}


_ODATA = {name: f"${name}" for name in ("select", "top", "search", "filter", "orderby")}


def path_id(value: str) -> str:
    """An id as a part of a path. Whatever is no id is refused, so it cannot lead to another part of the API."""
    if not _ID.fullmatch(value.strip()):
        raise ToolError("That is not an id from Microsoft. Look for the entry first and use its id.")
    return quote(value.strip(), safe="")


def part(item: Mapping[str, Any], name: str) -> dict[str, Any]:
    """The object in one field, empty when there is none."""
    value = item.get(name)
    return value if isinstance(value, dict) else {}


def count(limit: int, most: int) -> int:
    """A number of entries Microsoft accepts."""
    return max(1, min(limit, most))
