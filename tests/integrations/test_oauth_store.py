"""The database behind the SDK's sign-ins: atomic, encrypted, expiring, and forgetful about an old key."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from mcp.client.oauth import AuthContext, StoreKey
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from pai.config.models.integrations import IntegrationsConfig
from pai.security.encryption import configure_encryption_key
from pai.storage.models import IntegrationOAuthModel
from pai.storage.repositories.oauth_store import DatabaseOAuthStore

ANA = StoreKey(kind="tokens", context=AuthContext(server_url="https://demo.example/mcp", user_id="ana", account=None))
PENDING = StoreKey(kind="pending_authorization", id="abc")


async def test_a_value_changes_only_from_what_was_read(session_factory: async_sessionmaker[AsyncSession]) -> None:
    store = DatabaseOAuthStore(session_factory)
    assert await store.get(ANA) is None
    assert not await store.compare_and_set(ANA, "x", "one", None)
    assert await store.compare_and_set(ANA, None, "one", None)
    assert not await store.compare_and_set(ANA, None, "two", None)
    assert await store.compare_and_set(ANA, "one", "two", None) and await store.get(ANA) == "two"
    assert not await store.compare_and_set(ANA, "one", None, None)
    assert await store.compare_and_set(ANA, "two", None, None) and await store.get(ANA) is None


@pytest.mark.parametrize("first", [None, "old"])
async def test_of_many_writers_one_wins(tmp_path: Path, first: str | None) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/one.db")  # a file: every writer its own connection
    async with engine.begin() as connection:
        await connection.run_sync(IntegrationOAuthModel.metadata.create_all)
    store = DatabaseOAuthStore(async_sessionmaker(engine, expire_on_commit=False))
    if first is not None:
        await store.compare_and_set(ANA, None, first, None)
    won = await asyncio.gather(*(store.compare_and_set(ANA, first, f"new {n}", None) for n in range(8)))
    assert sum(won) == 1 and await store.get(ANA) == f"new {won.index(True)}"
    await engine.dispose()


async def test_values_are_encrypted_and_belong_to_a_user(session_factory: async_sessionmaker[AsyncSession]) -> None:
    store = DatabaseOAuthStore(session_factory)
    await store.compare_and_set(ANA, None, "secret-token", None)
    async with session_factory() as session:
        row = (await session.execute(select(IntegrationOAuthModel))).scalar_one()
    assert "secret-token" not in row.value and "ana" not in row.key and row.user_id == "ana"
    configure_encryption_key("another-key")
    assert await store.get(ANA) is None
    assert await store.compare_and_set(ANA, None, "fresh", None) and await store.get(ANA) == "fresh"


async def test_what_ran_out_is_gone(session_factory: async_sessionmaker[AsyncSession]) -> None:
    store = DatabaseOAuthStore(session_factory)
    assert await store.compare_and_set(PENDING, None, "half-way", -1)
    assert await store.get(PENDING) is None
    await store.compare_and_set(ANA, None, "one", 60)
    assert await store.get(ANA) == "one"
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(IntegrationOAuthModel)) == 1


@pytest.mark.parametrize(
    "address", ["http://10.0.0.5:8000", "ftp://x", "https://pai.example.com/app", "pai.example.com"]
)
def test_an_address_no_service_would_send_a_browser_to_is_refused(address: str) -> None:
    with pytest.raises(ValueError, match="without a path"):
        IntegrationsConfig(public_base_url=address)


def test_good_addresses(address: str = "https://pai.example.com") -> None:
    assert IntegrationsConfig(public_base_url=address + "/").public_base_url == address
    assert IntegrationsConfig(public_base_url="http://localhost:9000").public_base_url == "http://localhost:9000"
    assert IntegrationsConfig(public_base_url="").public_base_url is None
