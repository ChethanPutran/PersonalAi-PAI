"""FastAPI dependencies shared by the routes: current user, app context and source-device checks."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.app_context import PAIAppContext, get_app_context
from pai.security.two_factor import TwoFactorRefusal, admins_must_use_two_factor
from pai.storage.models import UserModel


async def get_db(
    context: PAIAppContext = Depends(get_app_context),
) -> AsyncIterator[AsyncSession]:
    """
    Yield a per-request AsyncSession.

    Commits on successful response, rolls back on exception, always closes.
    """
    async with context.database.session() as session:
        yield session


async def get_current_user(request: Request) -> str:
    """
    Return the authenticated user_id.

    The AuthMiddleware parses the JWT and stores the user_id on
    request.state.user_id before the route runs. If it's missing,
    the request was unauthenticated — reject.
    """
    user_id = getattr(request.state, "user_id", None)
    if not user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return user_id


async def user_is_admin(session: AsyncSession, user_id: str) -> bool:
    """The one admin determination (DB, so revoking is_admin takes effect immediately)."""
    result = await session.execute(select(UserModel).where(UserModel.id == user_id))
    user = result.scalar_one_or_none()
    return bool(user is not None and user.is_admin)


async def get_current_admin(
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
) -> str:
    """
    Require an authenticated admin. Returns the user_id.

    We hit the DB on every admin request so that revoking is_admin
    takes effect immediately (no stale JWT claim). When the server requires two-step verification for admins
    (``security.authentication.require_two_factor_for_admins``), an admin without it gets 403
    ``two_factor_setup_required`` until they turn it on in their Settings (PAI-SEC-014).
    """
    user = (await session.execute(select(UserModel).where(UserModel.id == user_id))).scalar_one_or_none()
    if user is None or not user.is_admin:
        raise HTTPException(status_code=403, detail="Admin access required")
    if admins_must_use_two_factor(context) and not user.two_factor_enabled_at:
        raise HTTPException(status_code=403, detail=TwoFactorRefusal.SETUP_REQUIRED.value)
    return user_id


SOURCE_DEVICE_HEADER = "X-PAI-Device-Id"


async def get_optional_user_id(request: Request) -> str | None:
    """The authenticated user id, or None (never raises)."""
    return getattr(request.state, "user_id", None)


async def get_source_device_id(
    request: Request,
    context: PAIAppContext = Depends(get_app_context),
    user_id: str | None = Depends(get_optional_user_id),
) -> str | None:
    """The device this request comes FROM (clients send it on every call), or None (web, scripts).

    Only used to tell "a device acting on itself" (local) from "acting on another device"
    (remote, needs the target's opt-in). A header claim only counts when it names a device owned
    by the logged-in user (ISS-0189); an unknown or foreign id is treated as "no source device",
    so it can never turn the per-device remote-access switches into a no-op.
    """
    scope = getattr(request.state, "device_scope", None)
    if scope:  # a device credential names its device itself: the header cannot claim another
        return scope
    claimed = (request.headers.get(SOURCE_DEVICE_HEADER) or "").strip()
    if not claimed:
        return None
    return await owned_source_device(context, user_id, claimed)


async def owned_source_device(context: PAIAppContext, user_id: str | None, claimed: str | None) -> str | None:
    """``claimed`` if it is a device of ``user_id``, else None (never raises)."""
    if not claimed or not user_id:
        return None
    try:
        device = await context.orchestrator.device_manager.get(claimed)
    except Exception:  # noqa: BLE001 - lookup failure means not owned (never raises)
        return None
    if device is None or getattr(device, "user_id", None) != user_id:
        return None
    return claimed
