"""Connections in the database: tokens are encrypted, everything belongs to one user, deleting leaves nothing."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.integrations import ConnectionStatus
from pai.security.encryption import configure_encryption_key
from pai.storage.repositories.integration import AlreadyConnectedError, IntegrationRepository
from pai.storage.user_purge import purge_user_rows

TOKEN = "planted-token-9f3a"
TABLES = ("integration_connections", "integration_tools", "integration_secrets")
Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture(autouse=True)
def key() -> Iterator[None]:
    configure_encryption_key("first-key")
    yield
    configure_encryption_key(None)


async def count(session: AsyncSession) -> list[int]:
    return [(await session.execute(text(f"SELECT count(*) FROM {t}"))).scalar_one() for t in TABLES]


async def test_the_token_is_stored_encrypted_and_only_its_owner_reads_it(session_factory: Sessions) -> None:
    async with session_factory() as session:
        repo = IntegrationRepository(session)
        row = await repo.create("ana", "github", "ana-dev", token=TOKEN)
        stored = (await session.execute(text("SELECT value FROM integration_secrets"))).scalar_one()
        assert TOKEN not in stored
        assert await repo.get_token("ana", row.id) == TOKEN
        assert await repo.get_token("bob", row.id) is None
        await repo.set_token(row, "newer")
        assert await repo.get_token("ana", row.id) == "newer"
        configure_encryption_key("second-key")  # a changed key makes the token unreadable, not an error
        assert await repo.get_token("ana", row.id) is None


async def test_another_user_can_neither_see_nor_change_a_connection(session_factory: Sessions) -> None:
    async with session_factory() as session:
        repo = IntegrationRepository(session)
        row = await repo.create("ana", "huggingface", "", token=None)
        await repo.save_tools(row, {"hf_fs": {}})
        assert await repo.get("bob", row.id) is None and await repo.list_for_user("bob") == []
        assert await repo.list_tools("bob", row.id) == []
        assert await repo.set_tool_enabled("bob", row.id, "hf_fs", enabled=False) is False
        assert await repo.delete("bob", row.id) is False
        assert (await repo.list_tools("ana"))[0].enabled is True


async def test_the_same_account_connects_once_and_two_accounts_may(session_factory: Sessions) -> None:
    async with session_factory() as session:
        repo = IntegrationRepository(session)
        await repo.create("ana", "github", "ana-dev", token=TOKEN)
        with pytest.raises(AlreadyConnectedError):
            await repo.create("ana", "github", "ana-dev", token=TOKEN)
        await repo.create("ana", "github", "ana-work", token=TOKEN)
        await repo.create("bob", "github", "ana-dev", token=TOKEN)
        assert [c.account_label for c in await repo.list_for_user("ana")] == ["ana-dev", "ana-work"]


async def test_refreshing_tools_keeps_the_users_switches_and_forgets_what_is_gone(session_factory: Sessions) -> None:
    async with session_factory() as session:
        repo = IntegrationRepository(session)
        row = await repo.create("ana", "github", "ana-dev", token=TOKEN)
        await repo.save_tools(row, {"list_issues": {"v": 1}, "get_me": {}})
        assert await repo.set_tool_enabled("ana", row.id, "list_issues", enabled=False) is True
        await repo.save_tools(row, {"list_issues": {"v": 2}, "list_commits": {}})
        tools = {t.name: (t.enabled, t.definition) for t in await repo.list_tools("ana", row.id)}
        assert tools == {"list_issues": (False, {"v": 2}), "list_commits": (True, {})}


async def test_a_refused_token_marks_the_connection_and_a_good_call_clears_it(session_factory: Sessions) -> None:
    async with session_factory() as session:
        repo = IntegrationRepository(session)
        row = await repo.create("ana", "github", "ana-dev", token=TOKEN)
        assert [await repo.mark_refused(row.user_id, row.id, "auth") for _ in range(2)] == [True, False]
        await session.refresh(row)
        assert (row.status, row.last_error) == (ConnectionStatus.NEEDS_RECONNECT, "auth")
        await repo.mark_working(row)
        assert (row.status, row.last_error) == (ConnectionStatus.ACTIVE, None)


@pytest.mark.parametrize("whole_account", [False, True])
async def test_disconnecting_or_deleting_the_account_leaves_no_row(
    session_factory: Sessions, whole_account: bool
) -> None:
    async with session_factory() as session:
        repo = IntegrationRepository(session)
        row = await repo.create("ana", "github", "ana-dev", token=TOKEN)
        await repo.save_tools(row, {"get_me": {}})
        assert await count(session) == [1, 1, 1]
        if whole_account:
            await purge_user_rows(session, "ana")
        else:
            assert await repo.delete("ana", row.id) is True
        assert await count(session) == [0, 0, 0]
