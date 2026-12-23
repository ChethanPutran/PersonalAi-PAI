"""Connecting, calling and disconnecting: only what works is stored, and each user reaches only their own."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.integrations import AuthKind, ConnectionStatus
from pai.integrations.catalog import ConnectorSpec
from pai.integrations.client import CallProblem, ServiceCallError, ServiceClient
from pai.integrations.service import BREAKER_FAILURES, BREAKER_SECONDS, IntegrationError, IntegrationService
from pai.security.encryption import configure_encryption_key
from pai.storage.repositories.integration import IntegrationRepository
from tests.integrations.fake_service import GOOD_TOKEN, FakeService

SEARCH = ("demo", "search", {"query": "milk", "limit": 1})


@dataclass
class Bench:
    integrations: IntegrationService
    service: FakeService
    sessions: async_sessionmaker[AsyncSession]
    changed: list[str]
    now: list[float] = field(default_factory=lambda: [1000.0])


@pytest.fixture
def bench(
    client: ServiceClient,
    service: FakeService,
    spec: ConnectorSpec,
    session_factory: async_sessionmaker[AsyncSession],
) -> Bench:
    changed: list[str] = []
    now = [1000.0]
    integrations = IntegrationService(
        {"demo": spec}, session_factory, client, on_change=changed.append, clock=lambda: now[0]
    )
    return Bench(integrations, service, session_factory, changed, now)


async def test_connecting_tries_the_token_and_remembers_whose_account_it_is(bench: Bench) -> None:
    row = await bench.integrations.connect("ana", "demo", f"  {GOOD_TOKEN}\n")
    assert (row.account_label, row.status) == ("ana-dev", ConnectionStatus.ACTIVE)
    assert await bench.integrations.call("ana", *SEARCH) == {"found": ["milk"]}
    assert set(bench.service.seen_tokens) == {f"Bearer {GOOD_TOKEN}"} and bench.changed == ["ana"]


async def test_a_token_that_does_not_work_is_not_stored(bench: Bench) -> None:
    with pytest.raises(ServiceCallError) as refused:
        await bench.integrations.connect("ana", "demo", "wrong")
    assert refused.value.problem is CallProblem.AUTH
    assert await bench.integrations.connections("ana") == [] and bench.changed == []


@pytest.mark.parametrize("token", [None, "", "  ", "two words", "line\nbreak", "é", "x" * 5000])
async def test_something_that_is_no_token_never_leaves_the_server(bench: Bench, token: str | None) -> None:
    with pytest.raises(IntegrationError, match="does not look like a token"):
        await bench.integrations.connect("ana", "demo", token)
    assert bench.service.seen_tokens == []


async def test_a_service_connects_once_and_an_unknown_one_not_at_all(bench: Bench) -> None:
    await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    with pytest.raises(IntegrationError, match="already connected"):
        await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    with pytest.raises(IntegrationError) as unknown:
        await bench.integrations.connect("ana", "nowhere", GOOD_TOKEN)
    assert unknown.value.status == 404


async def test_a_service_without_sign_in_gets_no_token(bench: Bench, spec: ConnectorSpec) -> None:
    bench.service.token = None
    open_spec = spec.model_copy(update={"auth": AuthKind.NONE, "account": None})
    bench.integrations.connectors = {"demo": open_spec}
    await bench.integrations.connect("ana", "demo", "a token nobody asked for")
    await bench.integrations.call("ana", *SEARCH)
    assert set(bench.service.seen_tokens) == {None}


async def test_another_user_cannot_use_or_change_a_connection(bench: Bench) -> None:
    row = await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    with pytest.raises(IntegrationError, match="not connected"):
        await bench.integrations.call("bob", *SEARCH)
    for attempt in (
        bench.integrations.disconnect("bob", row.id),
        bench.integrations.replace_token("bob", row.id, GOOD_TOKEN),
        bench.integrations.set_tool_enabled("bob", row.id, "search", enabled=False),
    ):
        with pytest.raises(IntegrationError) as refused:
            await attempt
        assert refused.value.status == 404
    assert await bench.integrations.call("ana", *SEARCH) == {"found": ["milk"]}


async def test_a_tool_switched_off_or_never_offered_is_not_called(bench: Bench) -> None:
    row = await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    await bench.integrations.set_tool_enabled("ana", row.id, "search", enabled=False)
    before = len(bench.service.seen_tokens)
    with pytest.raises(IntegrationError, match="switched off"):
        await bench.integrations.call("ana", *SEARCH)
    for tool in ("not_in_the_file", "needs_more"):
        with pytest.raises(IntegrationError):
            await bench.integrations.call("ana", "demo", tool, {})
    assert len(bench.service.seen_tokens) == before


async def test_a_refused_token_asks_for_a_new_one_and_a_new_one_repairs_it(bench: Bench) -> None:
    row = await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    await bench.integrations.set_tool_enabled("ana", row.id, "page", enabled=False)
    bench.service.token = "second-token"  # the first one ran out
    with pytest.raises(ServiceCallError):
        await bench.integrations.call("ana", *SEARCH)
    (stored,) = await bench.integrations.connections("ana")
    assert (stored.status, stored.last_error) == (ConnectionStatus.NEEDS_RECONNECT, "auth")
    with pytest.raises(ServiceCallError):
        await bench.integrations.replace_token("ana", row.id, "still-wrong")
    await bench.integrations.replace_token("ana", row.id, "second-token")
    (stored,) = await bench.integrations.connections("ana")
    assert (stored.status, stored.last_error) == (ConnectionStatus.ACTIVE, None)
    assert await bench.integrations.call("ana", *SEARCH) == {"found": ["milk"]}
    async with bench.sessions() as session:
        off = [t.name for t in await IntegrationRepository(session).list_tools("ana") if not t.enabled]
    assert off == ["page"]


async def test_a_token_the_server_can_no_longer_read_counts_as_refused(bench: Bench) -> None:
    await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    configure_encryption_key("another-key")
    before = len(bench.service.seen_tokens)
    with pytest.raises(ServiceCallError, match="Connect it again"):
        await bench.integrations.call("ana", *SEARCH)
    assert len(bench.service.seen_tokens) == before
    assert (await bench.integrations.connections("ana"))[0].status == ConnectionStatus.NEEDS_RECONNECT


async def test_a_service_that_keeps_failing_is_left_alone_for_a_while(bench: Bench) -> None:
    await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    bench.service.status = 503
    for _ in range(BREAKER_FAILURES):
        with pytest.raises(ServiceCallError):
            await bench.integrations.call("ana", *SEARCH)
    before = len(bench.service.seen_tokens)
    bench.service.status = None
    with pytest.raises(ServiceCallError, match="cannot be reached"):
        await bench.integrations.call("ana", *SEARCH)
    assert len(bench.service.seen_tokens) == before
    bench.now[0] += BREAKER_SECONDS
    assert await bench.integrations.call("ana", *SEARCH) == {"found": ["milk"]}


async def test_a_call_the_service_rejects_does_not_count_against_it(bench: Bench) -> None:
    await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    for _ in range(BREAKER_FAILURES + 1):
        with pytest.raises(ServiceCallError):
            await bench.integrations.call("ana", "demo", "fail", {"why": "no"})
    assert await bench.integrations.call("ana", *SEARCH) == {"found": ["milk"]}


async def test_disconnecting_ends_it(bench: Bench) -> None:
    row = await bench.integrations.connect("ana", "demo", GOOD_TOKEN)
    await bench.integrations.disconnect("ana", row.id)
    with pytest.raises(IntegrationError, match="not connected"):
        await bench.integrations.call("ana", *SEARCH)
    assert bench.changed == ["ana", "ana"]


async def test_a_daily_share_is_each_users_own(bench: Bench, full_spec: ConnectorSpec) -> None:
    bench.integrations.connectors = {"demo": full_spec}
    for user in ("ana", "ben"):
        await bench.integrations.connect(user, "demo", GOOD_TOKEN)
    for _ in range(2):
        await bench.integrations.call("ana", "demo", "note", {"text": "milk"})
    with pytest.raises(ServiceCallError, match="your 2 calls") as used_up:
        await bench.integrations.call("ana", "demo", "note", {"text": "milk"})
    assert used_up.value.problem is CallProblem.RATE_LIMITED
    assert await bench.integrations.call("ben", "demo", "note", {"text": "tea"}) == {"saved": "tea"}
