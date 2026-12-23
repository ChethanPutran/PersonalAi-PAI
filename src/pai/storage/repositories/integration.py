"""Persistence of connected services, their tools and their encrypted tokens. Every read and write names the owning
user, so one user can never see or change another's."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from cryptography.fernet import InvalidToken
from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pai.common.enums.integrations import ConnectionStatus
from pai.security.encryption import fernet_for
from pai.storage.models import IntegrationConnectionModel, IntegrationSecretModel, IntegrationToolModel

_PURPOSE = "pai-integrations"


class AlreadyConnectedError(Exception):
    """The user already connected this account of this service."""


class IntegrationRepository:
    """Connections of one database session. The caller commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ----------------------------------------------------------- connections

    async def list_for_user(self, user_id: str) -> list[IntegrationConnectionModel]:
        """The user's connections, oldest first."""
        model = IntegrationConnectionModel
        stmt = select(model).where(model.user_id == user_id).order_by(model.created_at)
        return list((await self._session.execute(stmt)).scalars().all())

    async def list_custom(self) -> list[IntegrationConnectionModel]:
        """Every user's connections to servers they added themselves. For the start of the server only."""
        stmt = select(IntegrationConnectionModel).where(IntegrationConnectionModel.custom_spec.is_not(None))
        return list((await self._session.execute(stmt)).scalars().all())

    async def get(self, user_id: str, connection_id: str) -> IntegrationConnectionModel | None:
        """The user's connection; None when it is not theirs or does not exist."""
        model = IntegrationConnectionModel
        stmt = select(model).where(model.id == connection_id, model.user_id == user_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create(
        self, user_id: str, connector_id: str, account_label: str, *, token: str | None
    ) -> IntegrationConnectionModel:
        """Store a working connection, its token encrypted. ``AlreadyConnectedError`` for the same account twice."""
        model = IntegrationConnectionModel
        same = select(model.id).where(
            model.user_id == user_id, model.connector_id == connector_id, model.account_label == account_label
        )
        if (await self._session.execute(same)).first() is not None:
            raise AlreadyConnectedError(connector_id)
        now = datetime.now(UTC)
        row = model(
            id=uuid4().hex,
            user_id=user_id,
            connector_id=connector_id,
            account_label=account_label,
            status=ConnectionStatus.ACTIVE,
            last_ok_at=now,
            created_at=now,
            updated_at=now,
        )
        self._session.add(row)
        await self._session.flush()
        if token is not None:
            await self.set_token(row, token)
        return row

    async def mark_working(self, row: IntegrationConnectionModel) -> None:
        """The service just accepted the user."""
        now = datetime.now(UTC)
        row.status, row.last_error, row.updated_at, row.last_ok_at = ConnectionStatus.ACTIVE, None, now, now
        await self._session.flush()

    async def mark_refused(self, user_id: str, connection_id: str, error: str) -> bool:
        """The service no longer accepts the user; ``error`` is a stable code. True only for the call that changed it,
        so of several calls refused at once one tells the user."""
        model = IntegrationConnectionModel
        stmt = (
            update(model)
            .where(model.id == connection_id, model.user_id == user_id)
            .where(model.status != ConnectionStatus.NEEDS_RECONNECT)
            .values(status=ConnectionStatus.NEEDS_RECONNECT, last_error=error, updated_at=datetime.now(UTC))
        )
        return cast("CursorResult[Any]", await self._session.execute(stmt)).rowcount > 0

    async def delete(self, user_id: str, connection_id: str) -> bool:
        """Remove the connection with its token and tools; False when it is not the user's."""
        if await self.get(user_id, connection_id) is None:
            return False
        # Named one by one: SQLite only cascades when foreign keys are switched on.
        for model in (IntegrationSecretModel, IntegrationToolModel):
            await self._session.execute(delete(model).where(model.connection_id == connection_id))
        await self._session.execute(
            delete(IntegrationConnectionModel).where(IntegrationConnectionModel.id == connection_id)
        )
        return True

    # ----------------------------------------------------------------- token

    async def set_token(self, row: IntegrationConnectionModel, token: str) -> None:
        """Store the connection's token, replacing an older one."""
        value = fernet_for(_PURPOSE).encrypt(token.encode()).decode("ascii")
        await self._session.merge(IntegrationSecretModel(connection_id=row.id, user_id=row.user_id, value=value))
        await self._session.flush()

    async def get_token(self, user_id: str, connection_id: str) -> str | None:
        """The token in clear; None when there is none, or it was written with another encryption key."""
        model = IntegrationSecretModel
        stmt = select(model.value).where(model.connection_id == connection_id, model.user_id == user_id)
        stored = (await self._session.execute(stmt)).scalar_one_or_none()
        if stored is None:
            return None
        try:
            return fernet_for(_PURPOSE).decrypt(stored.encode("ascii")).decode()
        except InvalidToken:
            return None

    # ----------------------------------------------------------------- tools

    async def save_tools(
        self,
        row: IntegrationConnectionModel,
        definitions: Mapping[str, dict[str, Any]],
        switch_off: Collection[str] = (),
    ) -> None:
        """Replace what the server offers. A tool the user switched off stays off; a tool that is gone is forgotten.
        ``switch_off``: tools the user has to look at first."""
        known = {t.name: t for t in await self.list_tools(row.user_id, row.id)}
        for name in known.keys() - definitions.keys():
            await self._session.delete(known[name])
        for name, definition in definitions.items():
            if name in known:
                known[name].definition = definition
                known[name].enabled = known[name].enabled and name not in switch_off
            else:
                self._session.add(
                    IntegrationToolModel(
                        connection_id=row.id,
                        name=name,
                        user_id=row.user_id,
                        definition=definition,
                        enabled=name not in switch_off,
                    )
                )
        await self._session.flush()

    async def list_tools(self, user_id: str, connection_id: str | None = None) -> list[IntegrationToolModel]:
        """The user's tools by name, of one connection or of all."""
        model = IntegrationToolModel
        stmt = select(model).where(model.user_id == user_id).order_by(model.connection_id, model.name)
        if connection_id is not None:
            stmt = stmt.where(model.connection_id == connection_id)
        return list((await self._session.execute(stmt)).scalars().all())

    async def set_tool_enabled(self, user_id: str, connection_id: str, name: str, *, enabled: bool) -> bool:
        """Switch one tool; False when the user has no such tool."""
        tool = next((t for t in await self.list_tools(user_id, connection_id) if t.name == name), None)
        if tool is None:
            return False
        tool.enabled = enabled
        await self._session.flush()
        return True
