"""One call to one MCP server: connect, ask, map every failure to a plain reason, close.

A connection is opened for each call. The services answer in a second or two, and a connection kept open per user and
service would need its own care for nothing gained.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Any

import httpx2
from mcp.client import ClientRequestContext
from mcp.client.client import Client
from mcp.client.oauth import AuthorizationRequiredError, OAuthError, OAuthUnavailableError
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import (
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    CallToolResult,
    ElicitationCapability,
    ElicitRequestFormParams,
    ElicitRequestParams,
    ElicitResult,
    TextContent,
)

from pai.common.extent import TRUNCATED
from pai.integrations.catalog import ConnectorSpec
from pai.integrations.custom import CustomSpec
from pai.integrations.pages import with_extent
from pai.tasks.failure import FailureClass
from pai_trace.tracer import get_tracer

LIST_TIMEOUT_SECONDS = 30
MAX_TOOL_PAGES = 20  # a server that never stops paging is cut off
MAX_ERROR_CHARS = 500  # of a tool's own error text
_MORE_SCOPES = "insufficient_scope"
#: Google's word for "yes, this time". Its other choices ("always allow ...") are never picked: PAI asks every time.
_ALLOW_ONCE = "ALLOW_ONCE"
#: Google's names for a "no", its administrator's or the user's own: nothing PAI may plan around.
_REFUSALS = ("AdminPolicyBlock", "UserDeniedAction")

#: What proves who is calling: a pasted token, a browser sign-in that renews itself, or nothing.
Credential = str | httpx2.Auth | None
#: Shows a service's question to the user. Returns when they approve and raises when they do not.
AskUser = Callable[[str], Awaitable[None]]


class CallProblem(StrEnum):
    """Why a call to a service failed: a stable code for the app, the audit log and ``last_error``."""

    AUTH = "auth"
    FORBIDDEN = "forbidden"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    BAD_REPLY = "bad_reply"
    NEEDS_USER = "needs_user"  # it wants an answer PAI cannot get or show
    TOOL_ERROR = "tool_error"  # the service answered: this call cannot work


_FAILURES: Mapping[CallProblem, FailureClass] = {
    CallProblem.AUTH: FailureClass.PERMISSION,
    CallProblem.FORBIDDEN: FailureClass.PERMISSION,
    CallProblem.RATE_LIMITED: FailureClass.RATE_LIMIT,
    CallProblem.UNAVAILABLE: FailureClass.EXTERNAL_SERVICE,
    CallProblem.TIMEOUT: FailureClass.TIMEOUT,
    CallProblem.BAD_REPLY: FailureClass.EXTERNAL_SERVICE,
    CallProblem.NEEDS_USER: FailureClass.PERMISSION,
    CallProblem.TOOL_ERROR: FailureClass.INVALID_INPUT,
}
_TEXTS: Mapping[CallProblem, str] = {
    CallProblem.AUTH: "{name} did not accept the sign-in. Connect it again.",
    CallProblem.FORBIDDEN: "{name} does not allow this with the access it was given.",
    CallProblem.RATE_LIMITED: "{name} gets too many requests right now. Try again later.",
    CallProblem.UNAVAILABLE: "{name} cannot be reached right now.",
    CallProblem.TIMEOUT: "{name} did not answer in time.",
    CallProblem.BAD_REPLY: "{name} sent an answer PAI cannot read.",
    CallProblem.NEEDS_USER: "{name} wants you to confirm this, and PAI could not ask you. Do it at {name} itself.",
}


class ServiceCallError(Exception):
    """A service could not do what was asked. The message is safe to show the user."""

    def __init__(self, problem: CallProblem, service: str, detail: str = "") -> None:
        super().__init__(detail or _TEXTS[problem].format(name=service))
        self.problem = problem
        self.failure = _FAILURES[problem]


@dataclass(frozen=True)
class ServerTool:
    """A tool as the server describes it. ``description`` is used only for a server the user added (``custom``)."""

    name: str
    input_schema: dict[str, Any]
    description: str = ""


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


def _yes_to(params: ElicitRequestParams) -> dict[str, str] | None:
    """The answer that says yes this once; None for a question that is more than a yes or no."""
    if not isinstance(params, ElicitRequestFormParams):
        return None
    fields: dict[str, Any] = params.requested_schema.get("properties") or {}
    if not fields:
        return {}
    name, field = next(iter(fields.items()))
    return {name: _ALLOW_ONCE} if len(fields) == 1 and _ALLOW_ONCE in (field.get("enum") or ()) else None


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
    if any(isinstance(leaf, MCPError) and leaf.code == MISSING_REQUIRED_CLIENT_CAPABILITY for leaf in leaves):
        return CallProblem.NEEDS_USER
    if any(isinstance(leaf, httpx2.TimeoutException) for leaf in leaves):
        return CallProblem.TIMEOUT
    if refusals:
        return _problem_of_status(refusals[-1])
    return (
        CallProblem.UNAVAILABLE if any(isinstance(leaf, httpx2.HTTPError) for leaf in leaves) else CallProblem.BAD_REPLY
    )


class ServiceClient:
    """Lists and calls the tools of connected services."""

    def __init__(
        self,
        *,
        max_result_bytes: int,
        transport: httpx2.AsyncBaseTransport | None = None,
        mounts: Mapping[str, httpx2.AsyncBaseTransport] | None = None,
        custom: Callable[[], httpx2.AsyncBaseTransport] | None = None,
    ) -> None:
        self._max_result_bytes = max_result_bytes
        self._transport = transport  # tests answer without a network
        self._mounts = mounts  # PAI's own servers, by address
        self._custom = custom  # makes the guarded network for a server a user added; None: the same as the others

    async def list_tools(self, spec: ConnectorSpec, credential: Credential) -> dict[str, ServerTool]:
        """What the server offers now, by name."""
        async with self._connect(spec, credential, LIST_TIMEOUT_SECONDS, "list") as client:
            tools: dict[str, ServerTool] = {}
            cursor: str | None = None
            for _ in range(MAX_TOOL_PAGES):
                page = await client.list_tools(cursor=cursor)
                tools |= {t.name: ServerTool(t.name, dict(t.input_schema), t.description or "") for t in page.tools}
                cursor = page.next_cursor
                if not cursor:
                    break
            return tools

    async def call(
        self,
        spec: ConnectorSpec,
        tool: str,
        arguments: dict[str, Any],
        credential: Credential,
        ask: AskUser | None = None,
    ) -> dict[str, Any]:
        """The result of one tool, at most ``max_result_bytes`` long. It is untrusted data.

        ``ask``: how to reach the user when the service wants a yes in the middle of the call. Without it PAI declares
        that it answers no questions, and the service refuses a call that needs one.
        """
        async with self._connect(spec, credential, spec.tools[tool].timeout_seconds, tool, ask) as client:
            result = await client.call_tool(spec.server_name(tool), arguments)
        text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
        if result.is_error and any(refusal in text for refusal in _REFUSALS):
            raise ServiceCallError(CallProblem.FORBIDDEN, spec.name)
        if result.is_error:
            raise ServiceCallError(
                CallProblem.TOOL_ERROR, spec.name, f"{spec.name}: {text.strip()[:MAX_ERROR_CHARS] or 'the call failed'}"
            )
        return with_extent(self._output(result, text))

    def _output(self, result: CallToolResult, text: str) -> dict[str, Any]:
        structured = result.structured_content
        if isinstance(structured, dict) and len(json.dumps(structured).encode()) <= self._max_result_bytes:
            return structured
        raw = text.encode()
        if len(raw) <= self._max_result_bytes:
            return _json_object(text) or {"text": text}
        return {TRUNCATED: True, "text": raw[: self._max_result_bytes].decode(errors="ignore")}

    @asynccontextmanager
    async def _connect(
        self, spec: ConnectorSpec, credential: Credential, seconds: float, what: str, ask: AskUser | None = None
    ) -> AsyncIterator[Client]:
        refusals: list[int] = []  # the SDK reports a 401, a 429 and a 503 all the same, so the status is kept here

        async def note_refusal(response: httpx2.Response) -> None:
            if response.is_error:
                refusals.append(response.status_code)
            else:  # a sign-in was renewed, or a retry worked: the refusal before it no longer explains anything
                refusals.clear()

        limit = asyncio.timeout(seconds)
        not_shown = False

        async def relay(context: ClientRequestContext, params: ElicitRequestParams) -> ElicitResult:
            nonlocal not_shown
            yes = _yes_to(params)
            if ask is None or yes is None:
                not_shown = True
                return ElicitResult(action="decline")
            limit.reschedule(None)  # a person takes the time they need
            await ask(params.message)
            limit.reschedule(asyncio.get_running_loop().time() + seconds)
            return ElicitResult(action="accept", content=dict(yes))

        guarded = isinstance(spec, CustomSpec)
        headers = {"Authorization": f"Bearer {credential}"} if isinstance(credential, str) else {}
        async with get_tracer().span("integration.call", connector=spec.id, tool=what) as span:
            try:
                async with (
                    limit,
                    httpx2.AsyncClient(
                        headers=headers,
                        auth=credential if isinstance(credential, httpx2.Auth) else None,
                        timeout=seconds,
                        transport=self._custom() if guarded and self._custom else self._transport,
                        mounts=None if guarded else self._mounts,
                        event_hooks={"response": [note_refusal]},
                    ) as http,
                    # Results are data nobody trusts, so checking them would only cost a second request.
                    Client(
                        streamable_http_client(spec.url, http_client=http),
                        validate_tool_results=False,
                        elicitation_callback=relay if ask else None,
                        elicitation_capabilities=ElicitationCapability(),  # forms only, never a link to open
                    ) as client,
                ):
                    yield client
                if not_shown:  # the service was told no, whatever it made of that
                    raise ServiceCallError(CallProblem.NEEDS_USER, spec.name)
            except Exception as err:
                problem = CallProblem.NEEDS_USER if not_shown else _problem_of(err, refusals)
                if problem is None:
                    raise
                span.set_attribute("problem", problem.value)
                raise ServiceCallError(problem, spec.name) from err
