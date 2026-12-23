"""Invite repository: the admin-issued registration invite codes (PAI-SEC-016). SQL only; the rules live in
``pai.security.registration``."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from pai.storage.models import RegistrationInviteModel
from pai.storage.repositories.base import BaseRepository

#: Invites the admin list shows (newest first); older ones stay in the table.
INVITE_LIST_LIMIT = 100


class InviteRepository(BaseRepository[RegistrationInviteModel]):
    """Reads and writes ``registration_invites``."""

    async def add(
        self,
        *,
        code_hash: str,
        email: str | None,
        note: str | None,
        created_by: str,
        expires_at: datetime,
    ) -> RegistrationInviteModel:
        """Store a new invite (the caller commits)."""
        invite = RegistrationInviteModel(
            code_hash=code_hash, email=email, note=note, created_by=created_by, expires_at=expires_at
        )
        self.session.add(invite)
        await self.session.flush()
        return invite

    async def get(self, invite_id: str) -> RegistrationInviteModel | None:
        """One invite by id."""
        return await self.session.get(RegistrationInviteModel, invite_id)

    async def get_by_hash(self, code_hash: str) -> RegistrationInviteModel | None:
        """The invite whose code hashes to ``code_hash``, whatever its state."""
        result = await self.session.execute(
            select(RegistrationInviteModel).where(RegistrationInviteModel.code_hash == code_hash)
        )
        return result.scalar_one_or_none()

    async def list_recent(self, limit: int = INVITE_LIST_LIMIT) -> list[RegistrationInviteModel]:
        """The newest invites first."""
        result = await self.session.execute(
            select(RegistrationInviteModel).order_by(RegistrationInviteModel.created_at.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def delete(self, invite: RegistrationInviteModel) -> None:
        """Remove an invite (the caller commits)."""
        await self.session.delete(invite)
        await self.session.flush()
