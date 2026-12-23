"""Signing in at a service in the browser (OAuth, PAI-PLG-019 5.5).

The MCP SDK does the protocol: finding the sign-in server, registering PAI, PKCE, state and issuer checks, refreshing.
This module adds what only PAI knows: which PAI account a browser is connecting. The app's login is not in that browser,
so a page names the account first, and everything after it is tied to a cookie of the browser that opened the page.
Without that, a link sent to somebody else would attach their account at the service to the sender's PAI.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx2
from loguru import logger
from mcp.client.oauth import (
    AuthorizationFailedError,
    OAuthApp,
    OAuthError,
    OAuthStore,
    RegisteredClient,
    ServerSettings,
)

from pai.common.enums.integrations import AuthKind, SignInClient
from pai.integrations.catalog import ConnectorSpec
from pai.integrations.servers.graph import MicrosoftSignIn
from pai.integrations.servers.local import LOCAL_SUFFIX
from pai.integrations.service import IntegrationError, IntegrationService

CLIENT_NAME = "PAI"
CALLBACK_ROUTE = "/integrations/oauth/{issuer_hash}/callback"
PAGE_ROUTE = "/integrations/oauth/start"
LINK_SECONDS = 60.0  # to open the page
SIGN_IN_SECONDS = 600  # to press its button and finish at the service
MAX_OPEN_PER_USER = 10
TIMEOUT_SECONDS = 30.0  # for each request to a sign-in server
_DECLINED = "access_denied"


@dataclass(frozen=True)
class SignInCompany:
    """A sign-in server where the owner registers PAI by hand."""

    issuer: str
    params: Mapping[str, str]  # what its sign-in page has to be told besides the standard
    lists_pkce: bool = True  # False: it supports PKCE, but its metadata does not say so
    names_itself: bool = True  # False: its metadata has a placeholder where its own address belongs


@dataclass(frozen=True)
class ClientKeys:
    """What a company gave the owner for PAI."""

    client_id: str
    client_secret: str = field(repr=False)


COMPANIES: dict[SignInClient, SignInCompany] = {
    # Without these two Google gives no refresh token, and the user would have to sign in every hour.
    SignInClient.GOOGLE: SignInCompany("https://accounts.google.com", {"access_type": "offline", "prompt": "consent"}),
    # Asking for consent each time would lock out people whose administrator gave it for them; choosing an account does not.
    SignInClient.MICROSOFT: SignInCompany(MicrosoftSignIn.PERSONAL, {"prompt": "select_account"}, lists_pkce=False),
    SignInClient.MICROSOFT_WORK: SignInCompany(
        MicrosoftSignIn.WORK, {"prompt": "select_account"}, lists_pkce=False, names_itself=False
    ),
}


def _settings(spec: ConnectorSpec, keys: Mapping[SignInClient, ClientKeys]) -> ServerSettings:
    if spec.client is None:
        return ServerSettings(scopes=spec.scopes or None)
    company, own = COMPANIES[spec.client], keys[spec.client]
    # One of PAI's own servers has an address that means nothing to the company, so it is not told.
    local = (urlsplit(spec.url).hostname or "").endswith(LOCAL_SUFFIX)
    unnamed: dict[str, str | None] = {"resource": None} if local else {}
    return ServerSettings(
        scopes=spec.scopes or None,
        client=RegisteredClient(issuer=company.issuer, client_id=own.client_id, client_secret=own.client_secret),
        authorization_params={**company.params, **unnamed},
        token_params=unnamed,
        assume_pkce_support=not company.lists_pkce,
        skip_issuer_metadata_validation=not company.names_itself,
    )


def build_oauth_app(
    connectors: Mapping[str, ConnectorSpec],
    store: OAuthStore,
    address: str,
    keys: Mapping[SignInClient, ClientKeys],
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    mounts: Mapping[str, httpx2.AsyncBaseTransport] | None = None,
) -> OAuthApp:
    """The one OAuth client of this server. ``address`` is where a browser reaches PAI's API;
    ``keys`` has an entry for every company the connectors name, ``mounts`` leads to PAI's own servers and
    ``transport`` answers without a network (tests)."""
    return OAuthApp(
        CLIENT_NAME,
        store=store,
        redirect_uri=address + CALLBACK_ROUTE,
        server_settings={
            spec.url: _settings(spec, keys) for spec in connectors.values() if spec.auth is AuthKind.OAUTH
        },
        http_client_factory=lambda: httpx2.AsyncClient(transport=transport, mounts=mounts, timeout=TIMEOUT_SECONDS),
    )


@dataclass
class _SignIn:
    """One sign-in on its way. ``browser`` is the cookie of the browser it belongs to."""

    user_id: str
    connector_id: str
    expires: float
    browser: str | None = None


class BrowserSignIn:
    """Takes a user from "Connect" in the app through the browser and back.

    What is on its way is kept in memory: a restart only means pressing Connect again.
    """

    def __init__(
        self,
        service: IntegrationService,
        address: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._service = service
        self._address = address
        self._clock = clock
        self._links: dict[str, _SignIn] = {}  # by the secret in the link
        self._started: dict[str, _SignIn] = {}  # by the browser's cookie

    @property
    def secure(self) -> bool:
        """Whether browsers reach this server over https, so its cookie may demand it."""
        return self._address.startswith("https:")

    def link(self, user_id: str, connector_id: str) -> str:
        """The address of the page that starts a sign-in: for one browser, to be opened within a minute."""
        spec = self._service.spec(connector_id)
        if spec.auth is not AuthKind.OAUTH:
            raise IntegrationError("no_sign_in_needed", f"{spec.name} is not connected through a sign-in page.")
        self._forget_expired()
        mine = [ticket for ticket, entry in self._links.items() if entry.user_id == user_id]
        for ticket in mine[: len(mine) - MAX_OPEN_PER_USER + 1]:
            del self._links[ticket]
        ticket = secrets.token_urlsafe(32)
        self._links[ticket] = _SignIn(user_id, connector_id, self._clock() + LINK_SECONDS)
        return f"{self._address}{PAGE_ROUTE}?{urlencode({'ticket': ticket})}"

    def open(self, ticket: str, browser: str | None) -> tuple[str, ConnectorSpec, str]:
        """The page is opened: whose account it is, the service, and the cookie to set.

        The first browser that opens a link keeps it, so a copied link is worth nothing afterwards.
        """
        entry = self._entry(self._links, ticket)
        if entry.browser is None:
            entry.browser = secrets.token_urlsafe(32)
            entry.expires = self._clock() + SIGN_IN_SECONDS
        elif not _same(entry.browser, browser):
            raise _expired()
        return entry.user_id, self._service.spec(entry.connector_id), entry.browser

    async def start(self, ticket: str, browser: str | None) -> str:
        """The button was pressed in the browser that opened the page: the address of the service's own sign-in."""
        entry = self._entry(self._links, ticket)
        if entry.browser is None or not _same(entry.browser, browser):
            raise _expired()
        del self._links[ticket]
        spec = self._service.spec(entry.connector_id)
        try:
            request = await self._service.oauth.auth(spec.url, user_id=entry.user_id).start_authorization(
                session_id=entry.browser
            )
        except OAuthError as err:
            logger.warning("Integrations: sign-in at {} cannot start: {} ({})", spec.id, err, err.reason)
            text = f"{spec.name} does not let PAI sign in right now. Try again later."
            raise IntegrationError("sign_in_unavailable", text, status=502) from err
        self._started[entry.browser] = entry
        return request.url

    async def finish(self, path_and_query: str, browser: str | None) -> ConnectorSpec:
        """The service sent the browser back: get the tokens and connect. The user comes from the cookie only."""
        entry = self._entry(self._started, browser or "")
        del self._started[browser or ""]
        spec = self._service.spec(entry.connector_id)
        try:
            await self._service.oauth.finish_authorization(
                self._address + path_and_query, user_id=entry.user_id, session_id=browser or ""
            )
        except AuthorizationFailedError as err:
            logger.info("Integrations: sign-in at {} failed: {} ({})", spec.id, err, err.reason)
            if err.reason == _DECLINED:
                text = f"{spec.name} was not connected, because access was not given."
                raise IntegrationError("sign_in_declined", text) from err
            raise IntegrationError("sign_in_failed", f"The sign-in at {spec.name} did not work. Try again.") from err
        except OAuthError as err:
            text = f"{spec.name} cannot be reached right now. Try again later."
            raise IntegrationError("sign_in_unavailable", text, status=502) from err
        await self._service.signed_in(entry.user_id, spec.id)
        return spec

    def _entry(self, entries: dict[str, _SignIn], key: str) -> _SignIn:
        entry = entries.get(key)
        if entry is None or entry.expires < self._clock():
            entries.pop(key, None)
            raise _expired()
        return entry

    def _forget_expired(self) -> None:
        now = self._clock()
        for entries in (self._links, self._started):
            for key in [key for key, entry in entries.items() if entry.expires < now]:
                del entries[key]


def _same(expected: str, given: str | None) -> bool:
    return given is not None and secrets.compare_digest(expected.encode(), given.encode())


def _expired() -> IntegrationError:
    text = "This sign-in link is no longer valid. Go back to PAI and press Connect again."
    return IntegrationError("sign_in_expired", text, status=410)
