"""Connecting by signing in at the service in a browser: the whole way on the real app against a real sign-in server,
and what a stolen link, a foreign browser or a replayed answer can do (nothing)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
import pytest_asyncio
import yaml
from fastapi import FastAPI
from mcp.client.oauth import issuer_hash
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl
from sqlalchemy import text

from pai.common.enums.integrations import AuthKind, ConnectionStatus, SignInClient
from pai.common.enums.permission import ConsentScope
from pai.config.app import SecretSettings
from pai.integrations import wiring
from pai.integrations.catalog import ConnectorSpec
from pai.integrations.client import CallProblem, ServiceCallError, ServiceClient
from pai.integrations.oauth import CALLBACK_ROUTE, COMPANIES, LINK_SECONDS, ClientKeys, SignInCompany, build_oauth_app
from pai.security.consent.binding import BindingMode, ParamBinding
from pai.server.factory import create_application
from tests.integrations.fake_service import MAX_BYTES, FakeService, build_server, running
from tests.integrations.fake_sign_in import ISSUER, FakeSignIn, sign_in_settings
from tests.leaks.helpers import isolated_config

HOME = "http://localhost:8000"
API = "/api/v1"
#: What the owner got for PAI at a company that does not let it register itself.
OWN = OAuthClientInformationFull(
    client_id="owners-app",
    client_secret="owners-secret",
    redirect_uris=[AnyUrl(f"{HOME}{API}/integrations/oauth/{issuer_hash(ISSUER)}/callback")],
    token_endpoint_auth_method="client_secret_post",
    scope="read",
)


@dataclass
class World:
    """PAI, the service, and one signed-in user of the app."""

    app: FastAPI
    service: FakeService
    sign_in: FakeSignIn
    ana: dict[str, str]
    ana_id: str

    def browser(self) -> httpx.AsyncClient:
        """A new browser: it has its own cookies and no login of PAI."""
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=HOME)

    async def link(self) -> str:
        async with self.browser() as pai:
            answer = await pai.post(f"{API}/integrations/demo/sign-in", headers=self.ana)
        assert answer.status_code == 200, answer.text
        return str(answer.json()["url"])

    async def at_the_service(self, url: str) -> str:
        """The user signs in at the service; the address it sends the browser back to."""
        async with httpx2.AsyncClient(transport=self.service) as web:
            answer = await web.get(url)
        assert answer.status_code == 302, answer.text
        return answer.headers["location"]

    async def press(self, browser: httpx.AsyncClient, link: str) -> httpx.Response:
        """Open the page and press its button."""
        page = await browser.get(link)
        assert page.status_code == 200, page.text
        ticket = re.search(r'name="ticket" value="([^"]+)"', page.text)
        assert ticket is not None
        return await browser.post(f"{API}/integrations/oauth/start", data={"ticket": ticket[1]})

    async def connect(self) -> httpx.Response:
        """The whole way; PAI's last page."""
        async with self.browser() as browser:
            onward = await self.press(browser, await self.link())
            assert onward.status_code == 303, onward.text
            return await browser.get(await self.at_the_service(onward.headers["location"]))

    async def connection(self) -> dict[str, Any] | None:
        async with self.browser() as pai:
            (shown,) = (await pai.get(f"{API}/integrations", headers=self.ana)).json()["services"]
        link: dict[str, Any] | None = shown["connection"]
        return link

    async def search(self) -> dict[str, Any]:
        """Use the service as a task would."""
        result: dict[str, Any] = await self.app.state.context.integrations.call(
            self.ana_id, "demo", "search", {"query": "milk", "limit": 1}
        )
        return result


@pytest_asyncio.fixture
async def world(
    tmp_path: Path, full_spec: ConnectorSpec, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> AsyncIterator[World]:
    """Parametrized with a dict, the connector file gets those entries too."""
    sign_in = FakeSignIn()
    company = SignInCompany(ISSUER, COMPANIES[SignInClient.GOOGLE].params)
    monkeypatch.setitem(COMPANIES, SignInClient.GOOGLE, company)
    async with running(build_server(auth_server_provider=sign_in, auth=sign_in_settings())) as service:
        service.token = None  # the server checks its own tokens
        folder = tmp_path / "connectors"
        folder.mkdir()
        spec = full_spec.model_dump(mode="json") | {"auth": "oauth", "token_help": "", "scopes": ["read"]}
        spec |= getattr(request, "param", {})
        (folder / "demo.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")
        config = isolated_config(tmp_path)
        config.integrations.enabled = True
        config.integrations.directory = str(folder)
        config.integrations.public_base_url = HOME
        config.secrets.integrations_google_client_id = OWN.client_id
        config.secrets.integrations_google_client_secret = OWN.client_secret
        client = ServiceClient(max_result_bytes=MAX_BYTES, transport=service)
        monkeypatch.setattr(wiring, "ServiceClient", lambda **_: client)
        monkeypatch.setattr(wiring, "build_oauth_app", partial(build_oauth_app, transport=service))
        app = create_application(config)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOME) as pai:
                account = {"email": "ana@example.com", "password": "correct-horse-1"}
                token = (await pai.post(f"{API}/auth/register", json=account)).json()["access_token"]
                ana = {"Authorization": f"Bearer {token}"}
                ana_id = (await pai.get(f"{API}/account/profile", headers=ana)).json()["id"]
            yield World(app, service, sign_in, ana, ana_id)


async def test_signing_in_connects_the_service(world: World) -> None:
    done = await world.connect()
    assert done.status_code == 200 and "Demo is connected" in done.text
    link = await world.connection()
    assert link is not None and (link["account"], link["status"]) == ("ana-dev", ConnectionStatus.ACTIVE)
    assert await world.search() == {"found": ["milk"]}
    async with world.app.state.context.database.session() as session:
        stored = " ".join(str(row) for row in (await session.execute(text("SELECT * FROM integration_oauth"))).all())
    secrets = [*world.sign_in.access, *world.sign_in.refresh]
    assert stored and not [secret for secret in secrets if secret in stored]


@pytest.mark.parametrize("world", [{"client": "google"}], indirect=True)
async def test_a_company_that_registers_nobody_gets_the_owners_client(world: World) -> None:
    world.sign_in.clients = {"owners-app": OWN}
    async with world.browser() as browser:
        onward = (await world.press(browser, await world.link())).headers["location"]
        asked = parse_qs(urlsplit(onward).query)
        assert asked["client_id"] == ["owners-app"] and asked["access_type"] == ["offline"]
        assert (await browser.get(await world.at_the_service(onward))).status_code == 200
    assert await world.search() == {"found": ["milk"]}
    assert list(world.sign_in.clients) == ["owners-app"], "PAI did not register itself"
    world.sign_in.forget(only_access=True)
    assert await world.search() == {"found": ["milk"]} and world.sign_in.refreshed == 1


def test_a_service_without_the_owners_client_is_not_offered(full_spec: ConnectorSpec) -> None:
    google = full_spec.model_copy(update={"id": "g", "auth": AuthKind.OAUTH, "client": SignInClient.GOOGLE})
    both = {"demo": full_spec, "g": google}
    assert set(wiring._usable(both, {})) == {"demo"}
    assert set(wiring._usable(both, {SignInClient.GOOGLE: ClientKeys("id", "secret")})) == {"demo", "g"}


@pytest.mark.parametrize("company", list(SignInClient))
def test_the_setup_guide_names_the_callback_the_company_must_know(company: SignInClient) -> None:
    name = "google" if company is SignInClient.GOOGLE else "microsoft"
    guide = Path(__file__).parents[2] / "docs" / "installation" / f"{name}-services.md"
    path = CALLBACK_ROUTE.format(issuer_hash=issuer_hash(COMPANIES[company].issuer))
    assert f"http://localhost:8000{API}{path}" in guide.read_text(encoding="utf-8")


def test_one_app_at_microsoft_serves_both_kinds_of_account() -> None:
    both = {SignInClient.MICROSOFT, SignInClient.MICROSOFT_WORK}
    own = SecretSettings.model_construct(
        integrations_microsoft_client_id="id", integrations_microsoft_client_secret="secret"
    )
    assert set(wiring._client_keys(own)) == both
    half = SecretSettings.model_construct(integrations_microsoft_client_id="id")
    assert not wiring._client_keys(half), "a key without its secret is worth nothing"


async def test_the_page_names_the_account_and_cannot_be_framed_or_scripted(world: World) -> None:
    async with world.browser() as browser:
        page = await browser.get(await world.link())
    assert "ana@example.com" in page.text and "<script" not in page.text
    assert page.headers["x-frame-options"] == "DENY" and "default-src 'none'" in page.headers["content-security-policy"]
    cookie = page.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/api/v1/integrations/oauth" in cookie


async def test_a_link_belongs_to_the_first_browser_that_opens_it(world: World) -> None:
    link = await world.link()
    async with world.browser() as ana, world.browser() as ben:
        assert (await ana.get(link)).status_code == 200
        assert (await ben.get(link)).status_code == 410
        assert (await ana.get(link)).status_code == 200  # reloading her own page is fine
        ticket = link.split("ticket=")[1]
        assert (await ben.post(f"{API}/integrations/oauth/start", data={"ticket": ticket})).status_code == 410
        assert (await ana.post(f"{API}/integrations/oauth/start", data={"ticket": ticket})).status_code == 303
        assert (await ana.post(f"{API}/integrations/oauth/start", data={"ticket": ticket})).status_code == 410


async def test_the_button_does_nothing_for_a_page_that_was_never_opened(world: World) -> None:
    ticket = (await world.link()).split("ticket=")[1]
    async with world.browser() as browser:  # another site posts the form: the account was never shown
        assert (await browser.post(f"{API}/integrations/oauth/start", data={"ticket": ticket})).status_code == 410


async def test_an_answer_counts_only_in_the_browser_that_asked_and_only_once(world: World) -> None:
    async with world.browser() as ana, world.browser() as ben:
        onward = await world.press(ana, await world.link())
        back = await world.at_the_service(onward.headers["location"])
        assert (await ben.get(back)).status_code == 410
        await world.press(ben, await world.link())  # even one in the middle of a sign-in of their own
        assert (await ben.get(back)).status_code == 409
        assert await world.connection() is None
        assert (await ana.get(back)).status_code == 200
        assert (await ana.get(back)).status_code == 410


async def test_an_answer_from_another_sign_in_server_is_refused(world: World) -> None:
    async with world.browser() as browser:
        onward = await world.press(browser, await world.link())
        back = await world.at_the_service(onward.headers["location"])
        wrong = re.sub(r"oauth/[0-9a-f]{32}/", f"oauth/{'0' * 32}/", back)
        assert (await browser.get(wrong)).status_code == 409
    assert await world.connection() is None


async def test_saying_no_at_the_service_connects_nothing(world: World) -> None:
    world.sign_in.declines = True
    done = await world.connect()
    assert done.status_code == 409 and "access was not given" in done.text
    assert await world.connection() is None


async def test_a_link_runs_out(world: World) -> None:
    link = await world.link()
    now = world.app.state.context.integration_sign_in._clock()
    world.app.state.context.integration_sign_in._clock = lambda: now + LINK_SECONDS + 1
    async with world.browser() as browser:
        assert (await browser.get(link)).status_code == 410


async def test_many_calls_at_once_renew_the_sign_in_once(world: World) -> None:
    await world.connect()
    world.sign_in.forget(only_access=True)
    results = await asyncio.gather(*(world.search() for _ in range(5)))
    assert results == [{"found": ["milk"]}] * 5 and world.sign_in.refreshed == 1


async def test_a_sign_in_that_ended_asks_to_connect_again_and_that_brings_it_back(world: World) -> None:
    await world.connect()
    before = await world.connection()
    integrations = world.app.state.context.integrations
    await integrations.set_tool_enabled(world.ana_id, before["id"], "send", enabled=False)
    world.sign_in.forget()
    refused = await asyncio.gather(*(world.search() for _ in range(3)), return_exceptions=True)
    problems = [error.problem for error in refused if isinstance(error, ServiceCallError)]
    assert problems == [CallProblem.AUTH] * 3
    assert (await world.connection())["status"] == ConnectionStatus.NEEDS_RECONNECT
    async with world.browser() as pai:
        told = (await pai.get(f"{API}/notifications", headers=world.ana)).json()["items"]
    assert [(n["kind"], n["level"], n["title"], n["subject_id"]) for n in told] == [
        ("integration", "attention", "Connect Demo again", "demo")
    ]

    assert (await world.connect()).status_code == 200
    after = await world.connection()
    assert (after["id"], after["status"]) == (before["id"], ConnectionStatus.ACTIVE)
    assert after["tools_on"] == after["tools_total"] - 1, "a tool that was switched off stays off"
    assert await world.search() == {"found": ["milk"]}


@pytest.mark.parametrize("reachable", [True, False])
async def test_disconnecting_forgets_the_sign_in_even_when_the_service_is_away(world: World, reachable: bool) -> None:
    await world.connect()
    world.service.dead = not reachable
    async with world.browser() as pai:
        gone = await pai.delete(f"{API}/integrations/{(await world.connection())['id']}", headers=world.ana)
    assert gone.status_code == 204 and bool(world.sign_in.revoked) is reachable
    oauth = world.app.state.context.integrations.oauth.auth("https://demo.example/mcp", user_id=world.ana_id)
    assert await oauth.get_tokens() is None


async def test_disconnecting_takes_back_what_was_allowed_for_good(world: World) -> None:
    await world.connect()
    consents = world.app.state.context.orchestrator.security_manager.consents
    for capability in ("demo.note", "other.note"):
        await consents.create_grant(
            user_id=world.ana_id,
            plugin_id=capability.split(".")[0],
            capability=capability,
            device_id="self",
            scope=ConsentScope.ALWAYS,
            session_id=None,
            binding=ParamBinding(mode=BindingMode.ANY),
            parameters={},
            risk="medium",
            days=None,
            granted_by=world.ana_id,
            allowed_scopes=[ConsentScope.ALWAYS],
        )
    link = await world.connection()
    assert link is not None
    await world.app.state.context.integrations.disconnect(world.ana_id, link["id"])
    assert [grant.capability for grant in await consents.list_grants(world.ana_id)] == ["other.note"]


async def test_a_service_that_fails_after_the_sign_in_leaves_nothing_behind(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> None:
        raise ServiceCallError(CallProblem.UNAVAILABLE, "Demo")

    monkeypatch.setattr(world.app.state.context.integrations._client, "list_tools", broken)
    done = await world.connect()
    assert done.status_code == 502 and "cannot be reached" in done.text
    assert await world.connection() is None and world.sign_in.revoked


async def test_a_token_is_not_accepted_and_without_an_address_the_reason_is_said(world: World) -> None:
    async with world.browser() as pai:
        token = await pai.post(f"{API}/integrations/demo/connect", json={"token": "abc"}, headers=world.ana)
        assert (token.status_code, token.json()["detail"]["code"]) == (409, "needs_sign_in")
        assert (await pai.post(f"{API}/integrations/nope/sign-in", headers=world.ana)).status_code == 404
        assert (await pai.post(f"{API}/integrations/demo/sign-in")).status_code == 401
        for path in ("oauth/tools", "oauth/start/more", f"oauth/{'g' * 32}/callback"):
            assert (await pai.get(f"{API}/integrations/{path}")).status_code == 401, "only the two pages are public"
        world.app.state.context.integration_sign_in = None
        none = await pai.post(f"{API}/integrations/demo/sign-in", headers=world.ana)
        assert (none.status_code, none.json()["detail"]["code"]) == (409, "no_public_address")


def test_only_a_service_with_a_sign_in_page_has_scopes(spec: ConnectorSpec) -> None:
    assert spec.auth is AuthKind.TOKEN
    with pytest.raises(ValueError, match="scopes"):
        ConnectorSpec.model_validate(spec.model_dump(mode="json") | {"scopes": ["read"]})
