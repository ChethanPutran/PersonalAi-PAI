"""One call to one MCP server: connect, ask, map every failure to a plain reason, close.

A connection is opened for each call. The services answer in a second or two, and a connection kept open per user and
service would need its own care for nothing gained.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Any

import httpx2
from mcp.client.client import Client
from mcp.client.oauth import AuthorizationRequiredError, OAuthError, OAuthUnavailableError
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent

from pai.integrations.catalog import ConnectorSpec
from pai.tasks.failure import FailureClass
from pai_trace.tracer import get_tracer

LIST_TIMEOUT_SECONDS = 30
MAX_TOOL_PAGES = 20  # a server that never stops paging is cut off
MAX_ERROR_CHARS = 500  # of a tool's own error text
_MORE_SCOPES = "insufficient_scope"

#: What proves who is calling: a pasted token, a browser sign-in that renews itself, or nothing.
Credential = str | httpx2.Auth | None


class CallProblem(StrEnum):
    """Why a call to a service failed: a stable code for the app, the audit log and ``last_error``."""

    AUTH = "auth"
    FORBIDDEN = "forbidden"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    BAD_REPLY = "bad_reply"
    TOOL_ERROR = "tool_error"  # the service answered: this call cannot work


_FAILURES: Mapping[CallProblem, FailureClass] = {
    CallProblem.AUTH: FailureClass.PERMISSION,
    CallProblem.FORBIDDEN: FailureClass.PERMISSION,
    CallProblem.RATE_LIMITED: FailureClass.RATE_LIMIT,
    CallProblem.UNAVAILABLE: FailureClass.EXTERNAL_SERVICE,
    CallProblem.TIMEOUT: FailureClass.TIMEOUT,
    CallProblem.BAD_REPLY: FailureClass.EXTERNAL_SERVICE,
    CallProblem.TOOL_ERROR: FailureClass.INVALID_INPUT,
}
_TEXTS: Mapping[CallProblem, str] = {
    CallProblem.AUTH: "{name} did not accept the sign-in. Connect it again.",
    CallProblem.FORBIDDEN: "{name} does not allow this with the access it was given.",
    CallProblem.RATE_LIMITED: "{name} gets too many requests right now. Try again later.",
    CallProblem.UNAVAILABLE: "{name} cannot be reached right now.",
    CallProblem.TIMEOUT: "{name} did not answer in time.",
    CallProblem.BAD_REPLY: "{name} sent an answer PAI cannot read.",
}


class ServiceCallError(Exception):
    """A service could not do what was asked. The message is safe to show the user."""

    def __init__(self, problem: CallProblem, service: str, detail: str = "") -> None:
        super().__init__(detail or _TEXTS[problem].format(name=service))
        self.problem = problem
        self.failure = _FAILURES[problem]


@dataclass(frozen=True)
class ServerTool:
    """A tool as the server describes it. Its own texts are not kept: they are never shown to a model."""

    name: str
    input_schema: dict[str, Any]


def _problem_of_status(status: int) -> CallProblem:
    match status:
        case HTTPStatus.UNAUTHORIZED:
            return CallProblem.AUTH
        case HTTPStatus.FORBIDDEN:
            return CallProblem.FORBIDDEN
        case HTTPStatus.TOO_MANY_REQUESTS:
            return CallProblem.RATE_LIMITED
        case _ if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return CallProblem.UNAVAILABLE
        case _:
            return CallProblem.BAD_REPLY


def _json_object(text: str) -> dict[str, Any] | None:
    """The object a text spells out: many servers send their data only this way, and a later step needs its fields."""
    try:
        value = json.loads(text) if text.lstrip().startswith("{") else None
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _leaves(error: BaseException) -> list[BaseException]:
    """The errors inside a group (the SDK wraps what it raises), or the error itself."""
    if isinstance(error, BaseExceptionGroup):
        return [leaf for inner in error.exceptions for leaf in _leaves(inner)]
    return [error]


def _problem_of_sign_in(error: OAuthError) -> CallProblem:
    if isinstance(error, OAuthUnavailableError):
        return CallProblem.UNAVAILABLE
    if isinstance(error, AuthorizationRequiredError):
        return CallProblem.FORBIDDEN if error.reason == _MORE_SCOPES else CallProblem.AUTH
    return CallProblem.BAD_REPLY


def _problem_of(error: BaseException, refusals: list[int]) -> CallProblem | None:
    """What went wrong; None for an error that is not about the service (a bug, a cancelled request)."""
    if isinstance(error, TimeoutError):
        return CallProblem.TIMEOUT
    leaves = _leaves(error)
    if sign_in := next((leaf for leaf in leaves if isinstance(leaf, OAuthError)), None):
        return _problem_of_sign_in(sign_in)
    if not all(isinstance(leaf, MCPError | httpx2.HTTPError) for leaf in leaves):
        return None
    if any(isinstance(leaf, httpx2.TimeoutException) for leaf in leaves):
        return CallProblem.TIMEOUT
    if refusals:
        return _problem_of_status(refusals[-1])
    return (
        CallProblem.UNAVAILABLE if any(isinstance(leaf, httpx2.HTTPError) for leaf in leaves) else CallProblem.BAD_REPLY
    )


class ServiceClient:
    """Lists and calls the tools of connected services."""

    def __init__(self, *, max_result_bytes: int, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._max_result_bytes = max_result_bytes
        self._transport = transport  # tests answer without a network

    async def list_tools(self, spec: ConnectorSpec, credential: Credential) -> dict[str, ServerTool]:
        """What the server offers now, by name."""
        async with self._connect(spec, credential, LIST_TIMEOUT_SECONDS, "list") as client:
            tools: dict[str, ServerTool] = {}
            cursor: str | None = None
            for _ in range(MAX_TOOL_PAGES):
                page = await client.list_tools(cursor=cursor)
                tools |= {t.name: ServerTool(t.name, dict(t.input_schema)) for t in page.tools}
                cursor = page.next_cursor
                if not cursor:
                    break
            return tools

    async def call(
        self, spec: ConnectorSpec, tool: str, arguments: dict[str, Any], credential: Credential
    ) -> dict[str, Any]:
        """The result of one tool, at most ``max_result_bytes`` long. It is untrusted data."""
        async with self._connect(spec, credential, spec.tools[tool].timeout_seconds, tool) as client:
            result = await client.call_tool(spec.server_name(tool), arguments)
        text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
        if result.is_error:
            raise ServiceCallError(
                CallProblem.TOOL_ERROR, spec.name, f"{spec.name}: {text.strip()[:MAX_ERROR_CHARS] or 'the call failed'}"
            )
        return self._output(result, text)

    def _output(self, result: CallToolResult, text: str) -> dict[str, Any]:
        structured = result.structured_content
        if isinstance(structured, dict) and len(json.dumps(structured).encode()) <= self._max_result_bytes:
            return structured
        raw = text.encode()
        if len(raw) <= self._max_result_bytes:
            return _json_object(text) or {"text": text}
        return {"text": raw[: self._max_result_bytes].decode(errors="ignore"), "truncated": True}

    @asynccontextmanager
    async def _connect(
        self, spec: ConnectorSpec, credential: Credential, seconds: float, what: str
    ) -> AsyncIterator[Client]:
        refusals: list[int] = []  # the SDK reports a 401, a 429 and a 503 all the same, so the status is kept here

        async def note_refusal(response: httpx2.Response) -> None:
            if response.is_error:
                refusals.append(response.status_code)
            else:  # a sign-in was renewed, or a retry worked: the refusal before it no longer explains anything
                refusals.clear()

        headers = {"Authorization": f"Bearer {credential}"} if isinstance(credential, str) else {}
        async with get_tracer().span("integration.call", connector=spec.id, tool=what) as span:
            try:
                async with (
                    asyncio.timeout(seconds),
                    httpx2.AsyncClient(
                        headers=headers,
                        auth=credential if isinstance(credential, httpx2.Auth) else None,
                        timeout=seconds,
                        transport=self._transport,
                        event_hooks={"response": [note_refusal]},
                    ) as http,
                    # No callbacks: PAI declares that it answers no question a server asks in the middle of a call.
                    # Results are data nobody trusts, so checking them would only cost a second request.
                    Client(streamable_http_client(spec.url, http_client=http), validate_tool_results=False) as client,
                ):
                    yield client
            except Exception as err:
                problem = _problem_of(err, refusals)
                if problem is None:
                    raise
                span.set_attribute("problem", problem.value)
                raise ServiceCallError(problem, spec.name) from err
