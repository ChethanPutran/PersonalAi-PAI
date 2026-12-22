"""Trusted-device store behind ``POST/DELETE /devices/{id}/trust``.

History (ISS-0009): this module used to hold a policy ``check`` (trusted source, shell prefix, path roots,
confirmation) that nothing ever called and that would have raised ``AttributeError``
(``plugin_manager.lookup_capability`` exists nowhere). It was deleted, not wired: every one of its rules is already
enforced on the live path (``SecurityManager.authorize`` for confirmation and scopes, the device for the shell
whitelist and folder rules), so wiring a second, untested copy could only add conflicting decisions. What is left
is the trusted-device table the ``/trust`` routes write. Nothing reads it for a decision yet (recorded in
``design_docs/08_security/prompt_and_plugin_guards.md``).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.storage.models import TrustedDeviceModel


class PluginGuard:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    # ------------------------------------------------------------------
    # Trusted devices
    # ------------------------------------------------------------------

    async def is_device_trusted(self, user_id: str, device_id: str) -> bool:
        async with self.session_factory() as session:
            result = await session.execute(
                select(TrustedDeviceModel)
                .where(
                    TrustedDeviceModel.user_id == user_id,
                    TrustedDeviceModel.device_id == device_id,
                )
                .limit(1)
            )
            return result.scalar_one_or_none() is not None

    async def trust_device(self, user_id: str, device_id: str) -> None:
        async with self.session_factory() as session:
            existing = await session.execute(
                select(TrustedDeviceModel)
                .where(
                    TrustedDeviceModel.user_id == user_id,
                    TrustedDeviceModel.device_id == device_id,
                )
                .limit(1)
            )
            if existing.scalar_one_or_none() is None:
                session.add(
                    TrustedDeviceModel(
                        user_id=user_id,
                        device_id=device_id,
                    )
                )
                await session.commit()

    async def untrust_device(self, user_id: str, device_id: str) -> None:
        async with self.session_factory() as session:
            result = await session.execute(
                select(TrustedDeviceModel).where(
                    TrustedDeviceModel.user_id == user_id,
                    TrustedDeviceModel.device_id == device_id,
                )
            )
            row = result.scalar_one_or_none()
            if row is not None:
                await session.delete(row)
                await session.commit()
