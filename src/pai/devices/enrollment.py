"""Mint and redeem single-use device enrollment secrets (see ``security/tokens/device_scope.py``)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pai.security.tokens.device_scope import (
    ENROLLMENT_PREFIX,
    ENROLLMENT_TTL,
    hash_enrollment_secret,
    new_enrollment_secret,
)
from pai.storage.models import DeviceEnrollmentModel


async def mint_enrollment(session: AsyncSession, user_id: str, device_id: str) -> str:
    """A fresh secret for ``device_id`` (valid ``ENROLLMENT_TTL``, one use). Earlier unused secrets of that device
    are revoked, so only the newest one works."""
    now = datetime.now(UTC)
    await session.execute(
        update(DeviceEnrollmentModel)
        .where(DeviceEnrollmentModel.device_id == device_id, DeviceEnrollmentModel.used_at.is_(None))
        .values(used_at=now)
    )
    secret = new_enrollment_secret()
    session.add(
        DeviceEnrollmentModel(
            secret_hash=hash_enrollment_secret(secret),
            user_id=user_id,
            device_id=device_id,
            expires_at=now + ENROLLMENT_TTL,
        )
    )
    await session.flush()
    return secret


async def redeem_enrollment(session: AsyncSession, secret: str) -> tuple[str, str] | None:
    """``(user_id, device_id)`` and the secret is spent, or ``None`` (unknown, expired or already used).

    The spend is one conditional UPDATE, so two concurrent redemptions cannot both succeed."""
    if not secret or not secret.startswith(ENROLLMENT_PREFIX):
        return None
    digest, now = hash_enrollment_secret(secret), datetime.now(UTC)
    spent = await session.execute(
        update(DeviceEnrollmentModel)
        .where(
            DeviceEnrollmentModel.secret_hash == digest,
            DeviceEnrollmentModel.used_at.is_(None),
            DeviceEnrollmentModel.expires_at > now,
        )
        .values(used_at=now)
    )
    if spent.rowcount != 1:
        return None
    row = (
        await session.execute(select(DeviceEnrollmentModel).where(DeviceEnrollmentModel.secret_hash == digest))
    ).scalar_one()
    return row.user_id, row.device_id


async def revoke_enrollments(session: AsyncSession, device_id: str) -> None:
    """Spend every unused secret of ``device_id`` (it connected: a leftover secret has no further use)."""
    await session.execute(
        update(DeviceEnrollmentModel)
        .where(DeviceEnrollmentModel.device_id == device_id, DeviceEnrollmentModel.used_at.is_(None))
        .values(used_at=datetime.now(UTC))
    )
