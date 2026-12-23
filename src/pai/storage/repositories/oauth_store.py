"""Where the MCP SDK keeps sign-ins: tokens, registrations and half-finished sign-ins, encrypted, in the main database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from cryptography.fernet import InvalidToken
from mcp.client.oauth import StoreKey
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.security.encryption import fernet_for
from pai.storage.models import IntegrationOAuthModel

_PURPOSE = "pai-integrations"


class DatabaseOAuthStore:
    """The SDK's ``OAuthStore``. ``compare_and_set`` is atomic without a lock on both databases.

    The encrypted text differs on every write, so a row can be replaced "where it still holds the text that was read":
    of two writers that read the same value, one finds its row and the other does not.
    """

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def get(self, key: StoreKey, /) -> str | None:
        """The latest value; None when it is absent, expired or written with another encryption key."""
        async with self._sessions() as session:
            return _clear(await self._row(session, key))

    async def compare_and_set(self, key: StoreKey, expected: str | None, value: str | None, ttl: int | None, /) -> bool:
        """Store ``value`` (None deletes) if ``get`` would still return ``expected``; whether it was stored."""
        model = IntegrationOAuthModel
        now = datetime.now(UTC)
        async with self._sessions() as session:
            row = await self._row(session, key)
            if _clear(row) != expected:
                return False
            changes = {
                "value": "" if value is None else fernet_for(_PURPOSE).encrypt(value.encode()).decode("ascii"),
                "expires_at": None if ttl is None else now + timedelta(seconds=ttl),
            }
            if row is None:
                try:
                    user_id = key.context.user_id if key.context else None
                    await session.execute(insert(model).values(key=str(key), user_id=user_id, **changes))
                except IntegrityError:  # another writer was first
                    return False
            else:
                unchanged = (model.key == row.key, model.value == row.value)
                statement = (
                    delete(model).where(*unchanged)
                    if value is None
                    else update(model).where(*unchanged).values(**changes)
                )
                if (await session.execute(statement.returning(model.key))).first() is None:
                    return False
            await session.execute(delete(model).where(model.expires_at < now, model.key != str(key)))
            await session.commit()
            return True

    @staticmethod
    async def _row(session: AsyncSession, key: StoreKey) -> IntegrationOAuthModel | None:
        stmt = select(IntegrationOAuthModel).where(IntegrationOAuthModel.key == str(key))
        return (await session.execute(stmt)).scalar_one_or_none()


def _clear(row: IntegrationOAuthModel | None) -> str | None:
    """The value in clear, or None when it does not count (any more)."""
    if row is None:
        return None
    if row.expires_at is not None:
        expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)  # SQLite drops it
        if expires <= datetime.now(UTC):
            return None
    try:
        return fernet_for(_PURPOSE).decrypt(row.value.encode("ascii")).decode()
    except InvalidToken:
        return None
