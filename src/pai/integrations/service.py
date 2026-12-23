"""The services a user connected: connecting, checking, calling and disconnecting (PAI-PLG-019).

It decides nothing about permissions. Whoever calls ``call`` has already been through authorization.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from loguru import logger
from mcp.client.oauth import OAuthApp, OAuthError
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.integrations import AuthKind, ConnectionStatus, CustomServers
from pai.integrations.capabilities import tool_entry
from pai.integrations.catalog import ConnectorSpec, SubjectSource
from pai.integrations.client import AskUser, CallProblem, Credential, ServiceCallError, ServiceClient
from pai.integrations.custom import (
    MAX_NAME_CHARS,
    MAX_SERVERS_PER_USER,
    CustomAddressError,
    CustomSpec,
    checked_address,
    clean,
    new_custom_spec,
    with_tools,
)
from pai.integrations.servers.local import LocalServers
from pai.integrations.tools import offered_tools
from pai.security.audit.logger import AuditLogger
from pai.security.audit.models import AuditEventType
from pai.storage.models import IntegrationConnectionModel, IntegrationToolModel
from pai.storage.repositories.integration import AlreadyConnectedError, IntegrationRepository
from pai.tasks.failure import FailureClass
from pai_providers.quota import QuotaLedger
from pai_providers.settings import ProviderQuota, QuotaPeriod

MAX_TOKEN_CHARS = 4000
MAX_ACCOUNT_CHARS = 200
MAX_SUBJECT_CHARS = 300
SUBJECT_SECONDS = 10.0  # the user is waiting for the question
SUBJECT_UNKNOWN = "PAI could not look it up. Check it at the service before you approve."
NO_PUBLIC_ADDRESS = "This server has no public address yet (integrations.public_base_url), so signing in cannot work."
BREAKER_FAILURES = 3
BREAKER_SECONDS = 120.0
#: Failures that say something about the service, not about this one call.
_SERVICE_DOWN = frozenset({CallProblem.UNAVAILABLE, CallProblem.TIMEOUT, CallProblem.BAD_REPLY})


class IntegrationError(Exception):
    """Something the user can act on. ``code`` is stable, the message is shown as it is."""

    failure = FailureClass.PERMISSION  # of a task: only the user can change it, so it is neither retried nor re-planned

    def __init__(self, code: str, message: str, *, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


_Definitions = dict[str, dict[str, Any]]  # tool name -> its parameters


def _unknown_service() -> IntegrationError:
    return IntegrationError("unknown_service", "PAI does not know this service.", status=404)


@dataclass(frozen=True)
class MissingService:
    """A service a request named that PAI cannot use for this user yet."""

    id: str
    name: str
    reconnect: bool  # it was connected before and has to be connected again


def _texts(value: Any) -> list[str]:
    """The values worth showing of one field: ``{"dateTime": ..., "timeZone": ...}`` is both."""
    if isinstance(value, dict):
        return [text for part in value.values() for text in _texts(part)]
    return [str(value)] if value not in (None, "") else []


@dataclass
class _Breaker:
    """Stops asking a service that keeps failing, for a while."""

    failures: int = 0
    open_until: float = 0.0


async def _ignore(user_id: str, what: str) -> None:
    """For a service that runs without the rest of PAI around it (tests)."""


class IntegrationService:
    """Connections of all users to the services in the catalogue."""

    def __init__(
        self,
        connectors: Mapping[str, ConnectorSpec],
        sessions: async_sessionmaker[AsyncSession],
        client: ServiceClient,
        *,
        on_change: Callable[[str], None] = lambda user_id: None,
        audit: AuditLogger | None = None,
        oauth: OAuthApp | None = None,
        forget_approvals: Callable[[str, str], Awaitable[object]] = _ignore,
        on_refused: Callable[[str, str], Awaitable[object]] = _ignore,
        usage: QuotaLedger | None = None,
        local_servers: LocalServers | None = None,
        custom_servers: CustomServers = CustomServers.OFF,
        custom_hosts: Collection[str] = (),  # internal hosts the servers users add may be on
        on_new: Callable[[ConnectorSpec], None] = lambda spec: None,  # told of every such server
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        #: The reviewed services and, once ``start`` ran, the servers users added. ``services_for`` is what one user sees.
        self.connectors: dict[str, ConnectorSpec] = dict(connectors)
        self._owners: dict[str, str] = {}  # custom server -> the user who added it
        self.custom_servers = custom_servers  # who may add one; the API asks
        self._custom_hosts = custom_hosts
        self._on_new = on_new
        self._sessions = sessions
        self._client = client
        self._on_change = on_change  # told the user id whenever the tools a user can reach may differ
        self._audit = audit
        self._forget_approvals = forget_approvals  # (user id, capability): what the user once allowed for good
        self._on_refused = on_refused  # (user id, connector id): the user has to connect it again
        self._oauth = oauth  # None: this server has no address a service could send a browser back to
        self._usage = usage or QuotaLedger()  # calls with a daily share
        self._local_servers = local_servers or LocalServers({})
        self._clock = clock
        self._breakers: dict[tuple[str, str], _Breaker] = {}

    async def start(self) -> None:
        """Start PAI's own MCP servers and read the ones users added."""
        await self._local_servers.start()
        if self.custom_servers is CustomServers.OFF:
            return
        async with self._sessions() as session:
            rows = await IntegrationRepository(session).list_custom()
        for row in rows:
            try:
                self._know(CustomSpec.model_validate(row.custom_spec), row.user_id)
            except ValidationError as err:
                logger.warning("Integrations: the server of connection {} cannot be used: {}", row.id, err)

    async def shutdown(self) -> None:
        """Stop PAI's own MCP servers."""
        await self._local_servers.shutdown()

    # ------------------------------------------------------------ connecting

    @property
    def oauth(self) -> OAuthApp:
        """The client for browser sign-ins; ``IntegrationError`` when this server has no address for them."""
        if self._oauth is None:
            raise IntegrationError("no_public_address", NO_PUBLIC_ADDRESS)
        return self._oauth

    async def connections(self, user_id: str) -> list[IntegrationConnectionModel]:
        """The user's connections, oldest first."""
        async with self._sessions() as session:
            return await IntegrationRepository(session).list_for_user(user_id)

    async def tools(self, user_id: str) -> list[IntegrationToolModel]:
        """The tools of all the user's connections, by name."""
        async with self._sessions() as session:
            return await IntegrationRepository(session).list_tools(user_id)

    async def connect(self, user_id: str, connector_id: str, token: str | None = None) -> IntegrationConnectionModel:
        """Connect a service after trying it: only a token that works is stored."""
        spec = self.spec(connector_id)
        if isinstance(spec, CustomSpec):
            raise _unknown_service()  # it was connected when it was added
        token = self._checked_token(spec, token)
        _, tools = await self._ask_for_tools(spec, token)
        account = await self._account(spec, token)
        async with self._sessions() as session:
            repo = IntegrationRepository(session)
            if any(c.connector_id == spec.id for c in await repo.list_for_user(user_id)):
                raise IntegrationError("already_connected", f"{spec.name} is already connected.")
            try:
                row = await repo.create(user_id, spec.id, account, token=token)
            except AlreadyConnectedError as err:
                raise IntegrationError("already_connected", f"{spec.name} is already connected.") from err
            await repo.save_tools(row, tools)
            await session.commit()
        self._forget_failures(user_id, spec.id)
        self._changed(user_id, spec.id, "connected")
        return row

    async def signed_in(self, user_id: str, connector_id: str) -> None:
        """The user signed in at a service in their browser: connect it, or bring its connection back to life."""
        spec = self.spec(connector_id)
        credential = self._sign_in_of(spec, user_id)
        row = await self._connection_to(user_id, spec.id)
        try:
            _, tools = await self._ask_for_tools(spec, credential)
            account = await self._account(spec, credential)
        except ServiceCallError:
            if row is None:
                await self._forget_sign_in(spec, user_id)
            raise
        async with self._sessions() as session:
            repo = IntegrationRepository(session)
            current = await repo.get(user_id, row.id) if row is not None else None
            if current is None:
                current = await repo.create(user_id, spec.id, account, token=None)
            else:
                current.account_label = account  # they may have signed in with another account this time
                await repo.mark_working(current)
            await repo.save_tools(current, tools)
            await session.commit()
        self._forget_failures(user_id, spec.id)
        self._changed(user_id, spec.id, "connected" if row is None else "connected again")

    async def replace_token(self, user_id: str, connection_id: str, token: str) -> None:
        """Give a connection a new token (an old one ran out), after trying it. The tools switched off stay off."""
        spec = self.spec((await self.connection(user_id, connection_id)).connector_id)
        checked = self._checked_token(spec, token)
        if checked is None:
            raise IntegrationError("no_token_needed", f"{spec.name} works without a token.")
        spec, tools = await self._ask_for_tools(spec, checked)
        async with self._sessions() as session:
            repo = IntegrationRepository(session)
            row = await self._row(repo, user_id, connection_id)
            await repo.set_token(row, checked)
            await self._save_tools(repo, row, spec, tools)
            await repo.mark_working(row)
            await session.commit()
        self._know_again(spec, user_id)
        self._forget_failures(user_id, spec.id)
        self._changed(user_id, spec.id, "given a new token")

    async def disconnect(self, user_id: str, connection_id: str) -> None:
        """Forget a connection with its token, its tools and what the user allowed them for good."""
        row = await self.connection(user_id, connection_id)
        spec = self.connectors.get(row.connector_id)  # None when its connector file was removed
        if spec is not None and spec.auth is AuthKind.OAUTH and self._oauth is not None:
            await self._forget_sign_in(spec, user_id)
        for tool in await self.tools(user_id):
            if tool.connection_id == row.id:
                await self._forget_approvals(user_id, f"{row.connector_id}.{tool.name}")
        async with self._sessions() as session:
            await IntegrationRepository(session).delete(user_id, connection_id)
            await session.commit()
        if self._owners.pop(row.connector_id, None) is not None:
            del self.connectors[row.connector_id]
        self._changed(user_id, row.connector_id, "disconnected")

    # ------------------------------------------------------- servers a user adds

    async def add_server(self, user_id: str, name: str, url: str, token: str | None) -> IntegrationConnectionModel:
        """Connect an MCP server by its address, after trying it. All its tools start switched off."""
        if self.custom_servers is CustomServers.OFF:
            raise IntegrationError("custom_servers_off", "Adding servers is switched off here.", status=403)
        name = clean(name, MAX_NAME_CHARS)
        if not name:
            raise IntegrationError("bad_name", "Give the server a name.", status=422)
        if any(name.casefold() == spec.name.casefold() for spec in self.services_for(user_id)):
            raise IntegrationError("name_taken", f"There is already a service called {name}. Choose another name.")
        if sum(owner == user_id for owner in self._owners.values()) >= MAX_SERVERS_PER_USER:
            raise IntegrationError("too_many_servers", f"You can add up to {MAX_SERVERS_PER_USER} servers.")
        try:
            address = checked_address(url, self._custom_hosts)
        except CustomAddressError as err:
            raise IntegrationError("bad_address", str(err), status=422) from err
        draft: ConnectorSpec = new_custom_spec(name, address, with_token=bool(token))
        checked = self._checked_token(draft, token)
        spec, tools = await self._ask_for_tools(draft, checked)
        async with self._sessions() as session:
            repo = IntegrationRepository(session)
            row = await repo.create(user_id, spec.id, str(urlsplit(address).netloc)[:MAX_ACCOUNT_CHARS], token=checked)
            await self._save_tools(repo, row, spec, tools)
            await session.commit()
        self._know_again(spec, user_id)
        self._changed(user_id, spec.id, f"added at {row.account_label}")
        return row

    async def look_again(self, user_id: str, connection_id: str) -> None:
        """Ask a server the user added what it offers now. What is new or different is off until the user looks at it."""
        spec = self.spec((await self.connection(user_id, connection_id)).connector_id)
        if not isinstance(spec, CustomSpec):
            raise IntegrationError("not_custom", f"{spec.name} is kept up to date by PAI.")
        async with self._sessions() as session:
            token = await IntegrationRepository(session).get_token(user_id, connection_id)
        fresh, tools = await self._ask_for_tools(spec, token)
        async with self._sessions() as session:
            repo = IntegrationRepository(session)
            await self._save_tools(repo, await self._row(repo, user_id, connection_id), fresh, tools)
            await session.commit()
        self._know_again(fresh, user_id)
        self._changed(user_id, spec.id, "looked at again")

    def services_for(self, user_id: str) -> list[ConnectorSpec]:
        """The reviewed services and the servers this user added."""
        return [spec for spec in self.connectors.values() if self._owners.get(spec.id, user_id) == user_id]

    def _know(self, spec: ConnectorSpec, owner: str) -> None:
        self._on_new(spec)
        self.connectors[spec.id] = spec
        self._owners[spec.id] = owner

    def _know_again(self, spec: ConnectorSpec, owner: str) -> None:
        if isinstance(spec, CustomSpec):
            self._know(spec, owner)

    async def _save_tools(
        self, repo: IntegrationRepository, row: IntegrationConnectionModel, spec: ConnectorSpec, tools: _Definitions
    ) -> None:
        if not isinstance(spec, CustomSpec):
            await repo.save_tools(row, tools)
            return
        before = CustomSpec.model_validate(row.custom_spec).tools if row.custom_spec else {}
        stored = {tool.name: tool.definition for tool in await repo.list_tools(row.user_id, row.id)}
        same = {name for name in tools if before.get(name) == spec.tools[name] and stored.get(name) == tools[name]}
        row.custom_spec = spec.model_dump(mode="json")
        await repo.save_tools(row, tools, switch_off=tools.keys() - same)

    async def set_tool_enabled(self, user_id: str, connection_id: str, tool: str, *, enabled: bool) -> None:
        """Switch one tool of a connection on or off."""
        row = await self.connection(user_id, connection_id)
        async with self._sessions() as session:
            repo = IntegrationRepository(session)
            if not await repo.set_tool_enabled(user_id, connection_id, tool, enabled=enabled):
                raise self._not_found()
            await session.commit()
        self._changed(user_id, row.connector_id, f"{tool} switched {'on' if enabled else 'off'}")

    # --------------------------------------------------------------- offering

    async def entries(self, user_id: str) -> dict[str, dict[str, Any]]:
        """Capability id -> description of every tool this user can use right now."""
        out: dict[str, dict[str, Any]] = {}
        async with self._sessions() as session:
            repo = IntegrationRepository(session)
            for row in await repo.list_for_user(user_id):
                spec = self.connectors.get(row.connector_id)
                if spec is None or row.status != ConnectionStatus.ACTIVE:
                    continue
                for tool in await repo.list_tools(user_id, row.id):
                    if tool.enabled and tool.name in spec.tools:  # a tool can leave the connector file later
                        out[spec.capability_id(tool.name)] = tool_entry(spec, tool.name, tool.definition)
        return out

    async def offers(self, user_id: str, capability: str) -> bool:
        """May this user use this tool now: connected, accepted by the service and not switched off?"""
        return capability in await self.entries(user_id)

    async def named_but_missing(self, user_id: str, text: str) -> list[MissingService]:
        """The services ``text`` calls by name that the user has not connected, or has to connect again."""
        named = [
            spec
            for spec in self.services_for(user_id)
            if re.search(rf"(?<!\w){re.escape(spec.name)}(?!\w)", text, re.I)
        ]
        if not named:
            return []
        status = {row.connector_id: row.status for row in await self.connections(user_id)}
        return [
            MissingService(spec.id, spec.name, reconnect=spec.id in status)
            for spec in named
            if status.get(spec.id) != ConnectionStatus.ACTIVE
        ]

    async def approval_facts(self, user_id: str, capability: str, arguments: dict[str, Any]) -> list[tuple[str, str]]:
        """What the user has to know before approving a call, looked up here and not written by a model: the account,
        and what an id in the call stands for."""
        connector_id, _, tool = capability.partition(".")
        spec = self.spec(connector_id)
        row = await self._connection_to(user_id, connector_id)
        account = row.account_label if row is not None else ""
        facts = [("Account", f"{spec.name} ({account})" if account else spec.name)]
        rule = spec.tools.get(tool)
        for source in rule.subject if rule is not None else ():
            facts.append((source.label, await self._subject(user_id, spec, source, arguments)))
        return facts

    async def _subject(
        self, user_id: str, spec: ConnectorSpec, source: SubjectSource, arguments: dict[str, Any]
    ) -> str:
        shared = {name: value for name, value in arguments.items() if name in spec.tools[source.tool].parameters}
        try:
            async with asyncio.timeout(SUBJECT_SECONDS):
                found = await self.call(user_id, spec.id, source.tool, shared)
        except (IntegrationError, ServiceCallError, TimeoutError) as err:
            logger.info("Integrations: {} could not say what a call is about: {}", spec.id, err)
            return SUBJECT_UNKNOWN
        texts = [text for name in source.fields for text in _texts(found.get(name))]
        return ", ".join(texts)[:MAX_SUBJECT_CHARS] or SUBJECT_UNKNOWN

    # --------------------------------------------------------------- calling

    async def call(
        self, user_id: str, connector_id: str, tool: str, arguments: dict[str, Any], ask: AskUser | None = None
    ) -> dict[str, Any]:
        """Run one tool of the user's connection. The result is untrusted data. ``ask``: see ``ServiceClient.call``."""
        spec = self.spec(connector_id)
        row = await self._connection_to(user_id, connector_id)
        if row is None or tool not in spec.tools:
            raise IntegrationError("not_connected", f"{spec.name} is not connected.")
        async with self._sessions() as session:
            repo = IntegrationRepository(session)
            if not any(t.name == tool and t.enabled for t in await repo.list_tools(user_id, row.id)):
                raise IntegrationError("tool_off", f"This action of {spec.name} is switched off.")
            credential: Credential = await repo.get_token(user_id, row.id)
        if spec.auth is AuthKind.OAUTH:
            credential = self._sign_in_of(spec, user_id)
        if spec.auth is AuthKind.TOKEN and credential is None:  # unreadable: the server's encryption key was changed
            await self._refused(user_id, row)
            raise ServiceCallError(CallProblem.AUTH, spec.name)
        self._check_breaker(user_id, spec)
        await self._spend(user_id, spec, tool)
        try:
            result = await self._client.call(spec, tool, arguments, credential, ask)
        except ServiceCallError as err:
            await self._note_failure(user_id, row, err)
            raise
        self._forget_failures(user_id, spec.id)
        return result

    # --------------------------------------------------------------- helpers

    async def _spend(self, user_id: str, spec: ConnectorSpec, tool: str) -> None:
        """Count a call of which each user has only so many a day."""
        limit = spec.tools[tool].daily_limit
        if limit is None:
            return
        share = ProviderQuota(limit=limit, period=QuotaPeriod.DAY)
        if not await self._usage.record(f"{user_id}:{spec.capability_id(tool)}", share):
            text = f"{spec.name}: your {limit} calls of this kind for today are used up. Try again tomorrow."
            raise ServiceCallError(CallProblem.RATE_LIMITED, spec.name, text)

    def _changed(self, user_id: str, connector_id: str, what: str) -> None:
        """The user changed a connection: write it to the audit log and refresh what they can reach."""
        if self._audit is not None:
            self._audit.record(
                AuditEventType.INTEGRATION_CHANGED, user_id=user_id, plugin_id=connector_id, allowed=True, reason=what
            )
        self._on_change(user_id)

    def spec(self, connector_id: str) -> ConnectorSpec:
        """The connector file of a service; ``IntegrationError`` ``unknown_service`` when there is none."""
        spec = self.connectors.get(connector_id)
        if spec is None:
            raise _unknown_service()
        return spec

    async def _connection_to(self, user_id: str, connector_id: str) -> IntegrationConnectionModel | None:
        return next((c for c in await self.connections(user_id) if c.connector_id == connector_id), None)

    def _sign_in_of(self, spec: ConnectorSpec, user_id: str) -> Credential:
        """The user's sign-in at a service: it renews itself while calls are made with it."""
        return self.oauth.auth(spec.url, user_id=user_id)

    async def _forget_sign_in(self, spec: ConnectorSpec, user_id: str) -> None:
        """Delete the tokens here, and tell the service they are no longer used when it can be reached."""
        if self._oauth is None:
            return
        try:
            await self._oauth.auth(spec.url, user_id=user_id).delete_tokens()
        except OAuthError as err:
            logger.warning("Integrations: the sign-in at {} was not given back: {}", spec.id, err)

    @staticmethod
    def _not_found() -> IntegrationError:
        return IntegrationError("not_found", "There is no such connection.", status=404)

    async def _row(self, repo: IntegrationRepository, user_id: str, connection_id: str) -> IntegrationConnectionModel:
        row = await repo.get(user_id, connection_id)
        if row is None:
            raise self._not_found()
        return row

    async def connection(self, user_id: str, connection_id: str) -> IntegrationConnectionModel:
        """One connection of the user; ``IntegrationError`` ``not_found`` when it is not theirs."""
        async with self._sessions() as session:
            return await self._row(IntegrationRepository(session), user_id, connection_id)

    @staticmethod
    def _checked_token(spec: ConnectorSpec, token: str | None) -> str | None:
        """The token to use, or an error. Anything but printable ASCII cannot be sent in a header."""
        if spec.auth is AuthKind.NONE:
            return None
        if spec.auth is AuthKind.OAUTH:
            raise IntegrationError("needs_sign_in", f"{spec.name} is connected by signing in, not with a token.")
        token = (token or "").strip()
        if not token or len(token) > MAX_TOKEN_CHARS or not token.isascii() or not token.isprintable() or " " in token:
            raise IntegrationError("bad_token", f"That does not look like a token of {spec.name}.", status=422)
        return token

    async def _ask_for_tools(self, spec: ConnectorSpec, credential: Credential) -> tuple[ConnectorSpec, _Definitions]:
        """What the service offers now, and for a server the user added also what is known about it."""
        listing = await self._client.list_tools(spec, credential)
        if isinstance(spec, CustomSpec):
            spec = with_tools(spec, {tool.name: (tool.description, tool.input_schema) for tool in listing.values()})
        tools = offered_tools(spec, listing)
        if not tools:
            raise ServiceCallError(CallProblem.BAD_REPLY, spec.name)
        return spec, tools

    async def _account(self, spec: ConnectorSpec, credential: Credential) -> str:
        """Whose account it is, as the service says; empty for a service without accounts."""
        if spec.account is None:
            return ""
        found: Any = await self._client.call(spec, spec.account.tool, {}, credential)
        for part in spec.account.field.split("."):
            found = found.get(part) if isinstance(found, dict) else None
        return str(found or "")[:MAX_ACCOUNT_CHARS]

    async def _refused(self, user_id: str, row: IntegrationConnectionModel) -> None:
        """The service refused the user: its tools are not offered until they connect again, and they are told once."""
        async with self._sessions() as session:
            changed = await IntegrationRepository(session).mark_refused(user_id, row.id, CallProblem.AUTH.value)
            await session.commit()
        if not changed:
            return
        logger.info("Integrations: {} of user {} needs to be connected again", row.connector_id, user_id)
        self._on_change(user_id)
        await self._on_refused(user_id, row.connector_id)

    async def _note_failure(self, user_id: str, row: IntegrationConnectionModel, err: ServiceCallError) -> None:
        if err.problem is CallProblem.AUTH:
            await self._refused(user_id, row)
        elif err.problem in _SERVICE_DOWN:
            breaker = self._breakers.setdefault((user_id, row.connector_id), _Breaker())
            breaker.failures += 1
            if breaker.failures >= BREAKER_FAILURES:
                breaker.open_until = self._clock() + BREAKER_SECONDS

    def _check_breaker(self, user_id: str, spec: ConnectorSpec) -> None:
        breaker = self._breakers.get((user_id, spec.id))
        if breaker is not None and self._clock() < breaker.open_until:
            raise ServiceCallError(CallProblem.UNAVAILABLE, spec.name)

    def _forget_failures(self, user_id: str, connector_id: str) -> None:
        self._breakers.pop((user_id, connector_id), None)
