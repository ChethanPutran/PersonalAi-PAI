"""MCP servers a user adds by address (PAI-PLG-019 5.8).

Nobody reviewed such a server, so what a connector file would say about it is built here from the server's own list, under
rules that hold for all of them: every tool may do anything, so it always asks; the server's texts are cleaned, cut and
marked as its own; and PAI only talks to public addresses, or to the hosts an admin named.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import socket
import unicodedata
from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx2
from pydantic import Field, field_validator

from pai.common.enums.integrations import AuthKind, ToolEffect
from pai.integrations.catalog import CUSTOM_PREFIX, ConnectorSpec, ToolRule
from pai.websearch.fetch import is_public_address

MAX_SERVERS_PER_USER = 20
MAX_TOOLS = 60
MAX_NAME_CHARS = 60
MAX_TOOL_TEXT_CHARS = 600
MAX_PARAMETER_TEXT_CHARS = 200
_PARAMETER = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

_SAYS = "The server says: "

Resolve = Callable[[str, int], Awaitable[list[str]]]


class CustomAddressError(ValueError):
    """An address PAI does not connect to. The message is for the user."""


class CustomSpec(ConnectorSpec):
    """What PAI knows about a server a user added, in the form of a connector file."""

    tools: dict[str, ToolRule] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if not value.startswith(CUSTOM_PREFIX):
            raise ValueError(f"must start with {CUSTOM_PREFIX}")
        return value

    @field_validator("url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        return value  # `checked_address` decided it, with the hosts an admin allows


def clean(text: object, limit: int) -> str:
    """One line of plain text: no control or invisible characters and no brackets that could look like a marker."""
    plain = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in str(text or "") if c not in "<>")
    return " ".join(plain.split())[:limit].strip()


def checked_address(url: str, hosts: Collection[str]) -> str:
    """The address of a server a user wants to add; ``hosts``: the internal ones an admin allows, also over http."""
    try:
        parts = urlsplit(url.strip())
        host, _ = parts.hostname, parts.port
    except ValueError as err:
        raise CustomAddressError("That is not a web address.") from err
    if not host or parts.scheme not in ("http", "https"):
        raise CustomAddressError("Enter the address of the server, like https://example.com/mcp.")
    if parts.username or parts.password:
        raise CustomAddressError("Leave the user name and password out of the address. Enter a token instead.")
    if host in hosts:
        return parts.geturl()
    if parts.scheme != "https":
        raise CustomAddressError("The address must start with https://.")
    numeric = re.fullmatch(r"[0-9.]+|.*:.*", host) is not None
    if host == "localhost" or (numeric and not is_public_address(host)):
        text = (
            f"{host} is an address inside a private network. An admin can allow it in integrations.custom_server_hosts."
        )
        raise CustomAddressError(text)
    return parts.geturl()


def new_custom_spec(name: str, url: str, *, with_token: bool) -> CustomSpec:
    """A server just added, before anybody asked it for its tools. Its id cannot be guessed from its name."""
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:20].strip("_") or "server"
    return CustomSpec(
        id=f"{CUSTOM_PREFIX}{slug}_{secrets.token_hex(4)}",
        name=name,
        description=f"A server you added, at {urlsplit(url).netloc}."[:300],
        auth=AuthKind.TOKEN if with_token else AuthKind.NONE,
        token_help="Enter the token the server's owner gave you." if with_token else "",
        url=url,
        keywords=name.lower(),
    )


def _tool_id(name: str) -> str:
    """PAI's form of a tool's name: ``getWeather`` and ``get-weather`` are ``get_weather``."""
    words = re.sub(r"[^a-z0-9]+", "_", _CAMEL.sub("_", name).lower()).strip("_")
    return words if words[:1].isalpha() else f"tool_{words}"


def _rule(spec: CustomSpec, name: str, about: str, schema: Mapping[str, Any]) -> ToolRule | None:
    found = schema.get("properties")
    parameters = found if isinstance(found, Mapping) else {}
    if any(not _PARAMETER.fullmatch(str(p)) for p in parameters):
        return None  # a name is read by a model as well, so it must look like one
    texts = {
        str(p): clean(value.get("description") if isinstance(value, Mapping) else "", MAX_PARAMETER_TEXT_CHARS)
        for p, value in parameters.items()
    }
    said = clean(about, MAX_TOOL_TEXT_CHARS) or "nothing about it"
    return ToolRule(
        effect=ToolEffect.UNKNOWN,
        on_server=name,
        description=f"A tool of {spec.name}, a server the user added. PAI did not check it. {_SAYS}{said}",
        parameters={p: text or f"The server does not say what {p} is." for p, text in texts.items()},
    )


def words_of_server(rule: ToolRule) -> str:
    """What the server says about a tool, without what PAI put before it for the model."""
    return rule.description.partition(_SAYS)[2]


def with_tools(spec: CustomSpec, listing: Mapping[str, tuple[str, Mapping[str, Any]]]) -> CustomSpec:
    """``spec`` with the tools the server has now. ``listing``: name -> (what the server says, its parameters)."""
    rules: dict[str, ToolRule] = {}
    for name, (about, schema) in sorted(listing.items())[:MAX_TOOLS]:
        key = _tool_id(name)[:MAX_NAME_CHARS]
        rule = _rule(spec, name, about, schema) if len(key) > 1 and key not in rules else None
        if rule is not None:
            rules[key] = rule
    return spec.model_copy(update={"tools": rules})


async def _resolve(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(entry[4][0]) for entry in found]


class PublicOnlyTransport(httpx2.AsyncBaseTransport):
    """The network for these servers. Every request, a redirect too, goes to the very address that was checked, so a name
    cannot mean a public address while it is checked and a private one afterwards."""

    def __init__(
        self,
        hosts: Collection[str] = (),
        *,
        network: httpx2.AsyncBaseTransport | None = None,
        resolve: Resolve = _resolve,
    ) -> None:
        self._hosts = hosts
        self._network = network or httpx2.AsyncHTTPTransport()
        self._resolve = resolve

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Send it, or fail like an address nobody answers at."""
        url = request.url
        if url.host in self._hosts:
            return await self._network.handle_async_request(request)
        if url.scheme != "https":
            raise httpx2.ConnectError("not https", request=request)
        try:
            addresses = await self._resolve(url.host, url.port or 443)
        except OSError as err:
            raise httpx2.ConnectError("unknown host", request=request) from err
        if not addresses or not all(is_public_address(address) for address in addresses):
            raise httpx2.ConnectError("not a public address", request=request)
        checked = httpx2.Request(
            request.method,
            url.copy_with(host=addresses[0]),
            headers=request.headers,  # the Host header still has the name
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": url.host},  # and so has the certificate
        )
        return await self._network.handle_async_request(checked)

    async def aclose(self) -> None:
        """Close the connections."""
        await self._network.aclose()
