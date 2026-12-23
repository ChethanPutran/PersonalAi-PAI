"""The signed-in user's two-step verification: status, set up, confirm, turn off, new recovery codes (PAI-SEC-014).

Setting up is two calls: ``setup`` (password again) makes a secret and returns it once with its ``otpauth://`` link;
``confirm`` with the first code from the authenticator app turns it on and returns ten recovery codes, once. Turning
it off, or making new recovery codes, needs the password AND a current code. Wrong codes count towards the same
five-per-five-minutes limit as sign-in.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_user, get_db
from pai.app_context import PAIAppContext, get_app_context
from pai.security.audit.models import AuditEventType
from pai.security.tokens.auth import averify_password
from pai.security.two_factor import (
    DIGITS,
    ISSUER,
    STEP_SECONDS,
    TwoFactorRefusal,
    admins_must_use_two_factor,
    check_code,
    decrypt_secret,
    encrypt_secret,
    grouped,
    hash_recovery_code,
    is_enabled,
    match_totp,
    new_recovery_codes,
    new_secret,
    otpauth_uri,
    qr_image,
    two_factor_for,
)
from pai.storage.models import UserModel

router = APIRouter(prefix="/account/two-factor", tags=["account"])


class TwoFactorStatus(BaseModel):
    """Whether two-step verification is on for the caller."""

    enabled: bool
    enabled_at: str | None = None
    recovery_codes_left: int = 0
    setup_pending: bool = False  # a secret was made but not confirmed yet
    required: bool = False  # this account is an admin and the server requires it for admins


class PasswordOnly(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class CodeOnly(BaseModel):
    code: str = Field(min_length=1, max_length=32)


class PasswordAndCode(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=32)


class TwoFactorSetup(BaseModel):
    """What the authenticator app needs. Shown once; never returned again after it is confirmed."""

    secret: str  # base32, in groups of four
    otpauth_uri: str
    # The same link as a QR code picture (``data:image/svg+xml`` URI) for the web Settings page (the app draws its own).
    qr_image: str
    issuer: str = ISSUER
    account: str
    digits: int = DIGITS
    period: int = STEP_SECONDS


class RecoveryCodes(BaseModel):
    """Ten single-use codes for when the authenticator app is not at hand. Shown once."""

    recovery_codes: list[str]


async def _user(session: AsyncSession, user_id: str) -> UserModel:
    user = await session.get(UserModel, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    return user


def _status(user: UserModel, context: PAIAppContext) -> TwoFactorStatus:
    enabled_at = user.two_factor_enabled_at
    return TwoFactorStatus(
        enabled=is_enabled(user),
        enabled_at=datetime.fromtimestamp(enabled_at, UTC).isoformat() if enabled_at else None,
        recovery_codes_left=len(user.two_factor_recovery or []) if is_enabled(user) else 0,
        setup_pending=bool(user.two_factor_secret) and not is_enabled(user),
        required=bool(user.is_admin and admins_must_use_two_factor(context)),
    )


def _audit(context: PAIAppContext, event: AuditEventType, user_id: str, reason: str, **metadata: Any) -> None:
    """Record a two-step change in the audit log (never a secret or a code)."""
    try:
        audit = context.orchestrator.security_manager.audit_logger
    except AttributeError:
        logger.warning("audit log unavailable; two-step event {} for user {} not recorded", event.value, user_id)
        return
    audit.record(
        event, user_id=user_id, capability="account.two_factor", allowed=True, reason=reason, metadata=metadata
    )


async def _check_password(user: UserModel, password: str) -> None:
    if not await averify_password(password, user.hashed_password):
        raise HTTPException(403, TwoFactorRefusal.WRONG_PASSWORD.value)


def _refuse_wrong_code(context: PAIAppContext, user_id: str) -> HTTPException:
    """Count a wrong code and build the refusal (429 once the account's tries are used up)."""
    if two_factor_for(context).attempts.failed(user_id):
        return HTTPException(429, TwoFactorRefusal.TOO_MANY_ATTEMPTS.value)
    return HTTPException(400, TwoFactorRefusal.INVALID_CODE.value)


def _guard_attempts(context: PAIAppContext, user_id: str) -> None:
    if two_factor_for(context).attempts.locked(user_id):
        raise HTTPException(429, TwoFactorRefusal.TOO_MANY_ATTEMPTS.value)


def _store_recovery_codes(user: UserModel) -> list[str]:
    codes = new_recovery_codes()
    user.two_factor_recovery = [hash_recovery_code(user.id, code) for code in codes]
    return codes


@router.get("", response_model=TwoFactorStatus)
async def two_factor_status(
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
) -> TwoFactorStatus:
    return _status(await _user(session, user_id), context)


@router.post("/setup", response_model=TwoFactorSetup)
async def two_factor_setup(
    payload: PasswordOnly,
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> TwoFactorSetup:
    """Make a new secret (replacing an unconfirmed one). 409 when two-step verification is already on."""
    user = await _user(session, user_id)
    if is_enabled(user):
        raise HTTPException(409, TwoFactorRefusal.ALREADY_ENABLED.value)
    await _check_password(user, payload.password)
    secret = new_secret()
    user.two_factor_secret = encrypt_secret(secret)
    user.two_factor_last_step = None
    await session.commit()
    link = otpauth_uri(secret, user.email)
    return TwoFactorSetup(secret=grouped(secret), otpauth_uri=link, qr_image=qr_image(link), account=user.email)


@router.post("/confirm", response_model=RecoveryCodes)
async def two_factor_confirm(
    payload: CodeOnly,
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
) -> RecoveryCodes:
    """Turn two-step verification on with the first code from the app; returns the recovery codes once."""
    user = await _user(session, user_id)
    if is_enabled(user):
        raise HTTPException(409, TwoFactorRefusal.ALREADY_ENABLED.value)
    secret = decrypt_secret(user.two_factor_secret)
    if secret is None:
        raise HTTPException(409, TwoFactorRefusal.NO_SETUP.value)
    _guard_attempts(context, user_id)
    step = match_totp(secret, payload.code, two_factor_for(context).now(), None)
    if step is None:
        raise _refuse_wrong_code(context, user_id)
    user.two_factor_last_step = step
    user.two_factor_enabled_at = int(two_factor_for(context).now())
    codes = _store_recovery_codes(user)
    await session.commit()
    two_factor_for(context).attempts.succeeded(user_id)
    _audit(context, AuditEventType.TWO_FACTOR_ENABLED, user_id, "two-step verification turned on")
    return RecoveryCodes(recovery_codes=codes)


@router.post("/disable", response_model=TwoFactorStatus)
async def two_factor_disable(
    payload: PasswordAndCode,
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
) -> TwoFactorStatus:
    """Turn it off (password and a current code or a recovery code). An admin cannot while the server requires it."""
    user = await _user(session, user_id)
    if not is_enabled(user):
        raise HTTPException(409, TwoFactorRefusal.NOT_ENABLED.value)
    if user.is_admin and admins_must_use_two_factor(context):
        raise HTTPException(403, TwoFactorRefusal.REQUIRED_FOR_ADMINS.value)
    await _check_password(user, payload.password)
    _guard_attempts(context, user_id)
    if check_code(user, payload.code, two_factor_for(context).now()) is None:
        raise _refuse_wrong_code(context, user_id)
    user.two_factor_secret = None
    user.two_factor_enabled_at = None
    user.two_factor_recovery = None
    user.two_factor_last_step = None
    await session.commit()
    two_factor_for(context).attempts.succeeded(user_id)
    _audit(context, AuditEventType.TWO_FACTOR_DISABLED, user_id, "two-step verification turned off by the user")
    return _status(user, context)


@router.post("/recovery-codes", response_model=RecoveryCodes)
async def two_factor_new_recovery_codes(
    payload: PasswordAndCode,
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    context: PAIAppContext = Depends(get_app_context),
) -> RecoveryCodes:
    """Ten new recovery codes (the old ones stop working); password and a current code."""
    user = await _user(session, user_id)
    if not is_enabled(user):
        raise HTTPException(409, TwoFactorRefusal.NOT_ENABLED.value)
    await _check_password(user, payload.password)
    _guard_attempts(context, user_id)
    if check_code(user, payload.code, two_factor_for(context).now()) is None:
        raise _refuse_wrong_code(context, user_id)
    codes = _store_recovery_codes(user)
    await session.commit()
    two_factor_for(context).attempts.succeeded(user_id)
    _audit(context, AuditEventType.TWO_FACTOR_RECOVERY_CODES, user_id, "new recovery codes made")
    return RecoveryCodes(recovery_codes=codes)
