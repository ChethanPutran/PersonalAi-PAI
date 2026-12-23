"""
Authentication routes: register, login, me.

The UserModel field for the stored hash is `hashed_password`. If your
model uses `password_hash` instead, replace the three references in
this file (`user.hashed_password` reads, `hashed_password=` write)
before running.
"""

from __future__ import annotations

import asyncio
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from loguru import logger
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.client_address import client_address
from pai.api.dependencies import get_current_user, get_db
from pai.api.security_headers import user_page_response
from pai.appearance import look_of_app, stamp_look
from pai.common.enums.account import AccountStatus, RegistrationMode
from pai.plugins.policies import apply_new_account_defaults
from pai.security.audit.models import AuditEventType
from pai.security.login_throttle import LoginThrottle
from pai.security.password_reset import ResetAttempts, ResetRefusal, code_matches, password_resets_for
from pai.security.registration.models import MAX_INVITE_CODE_INPUT_CHARS, RegistrationInfo, RegistrationPending
from pai.security.registration.rules import (
    REGISTER_ATTEMPTS_PER_ADDRESS,
    REGISTER_WINDOW_SECONDS,
    RegistrationRefusal,
    mode_from_settings,
)
from pai.security.registration.service import RegistrationRefusedError, RegistrationService
from pai.security.tokens.auth import (
    ahash_password,
    averify_password,
    create_access_token,
    decode_access_token,
)
from pai.security.tokens.login_revocation import login_guard_for, revoke_before_now, revoke_login_token
from pai.security.tokens.stream_ticket import STREAM_TICKET_TTL_S, issue_stream_ticket
from pai.security.two_factor import (
    CHALLENGE_TTL,
    CodeKind,
    TwoFactorRefusal,
    admins_must_use_two_factor,
    check_code,
    clear_sign_in_failures,
    create_challenge_token,
    decode_challenge_token,
    is_enabled,
    record_wrong_sign_in_code,
    sign_in_locked_for,
    two_factor_for,
)
from pai.storage.models import UserModel
from pai_trace.tracer import get_tracer

router = APIRouter(prefix="/auth", tags=["auth"])


# ============================================================
# Models
# ============================================================


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    # An admin-issued invite code (PAI-SEC-016): the account works at once, even while registration is closed.
    invite_code: str | None = Field(default=None, max_length=MAX_INVITE_CODE_INPUT_CHARS)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class ResetPasswordRequest(BaseModel):
    """The user's e-mail, the admin-issued reset code and the new password (same length rules as register)."""

    email: EmailStr
    code: str = Field(min_length=1, max_length=32)
    new_password: str = Field(min_length=8, max_length=72)


class ResetPasswordResponse(BaseModel):
    ok: bool = True


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    email: str
    is_admin: bool = False
    # An admin account that must turn on two-step verification before the admin API answers it (PAI-SEC-014).
    two_factor_setup_required: bool = False


class TwoFactorChallenge(BaseModel):
    """The password was right and the account uses two-step verification: send a code with this challenge to
    ``POST /auth/login/two-factor`` (within ``expires_in`` seconds). Not a login token."""

    two_factor_required: Literal[True] = True
    challenge_token: str
    methods: list[CodeKind]
    expires_in: int
    email: str


class TwoFactorLoginRequest(BaseModel):
    challenge_token: str = Field(min_length=1, max_length=2048)
    code: str = Field(min_length=1, max_length=32)


class LogoutResponse(BaseModel):
    ok: bool = True
    #: False when the token was issued before tokens carried an id: it cannot be ended alone and stays valid until
    #: it expires (use ``POST /auth/logout-all``).
    revoked: bool


class MeResponse(BaseModel):
    id: str
    email: str
    is_admin: bool = False
    created_at: str | None = None
    display_name: str | None = None
    timezone: str | None = None
    locale: str | None = None


# ============================================================
# Admin-promotion rules
# ============================================================


def _admin_emails() -> set[str]:
    """
    Emails listed in PAI_ADMIN_EMAILS are promoted to admin on next login.

    Comma-separated, case-insensitive:
        PAI_ADMIN_EMAILS=alice@x.com,bob@y.com
    """
    raw = os.environ.get("PAI_ADMIN_EMAILS", "").strip()
    if not raw:
        return set()
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def normalize_email(email: str) -> str:
    """One canonical spelling per address: surrounding blanks off, lower case."""
    return (email or "").strip().lower()


def _should_be_admin(email: str, is_first_user: bool) -> bool:
    # The first user in the system is always admin — this is what
    # lets you bootstrap a fresh install.
    if is_first_user:
        return True
    return normalize_email(email) in _admin_emails()


# ============================================================
# Register
# ============================================================


async def _announce(request: Request, name: str, **data: Any) -> None:
    """Put a ``user.*`` event on the bus for the admin Events tab. Ids and e-mail domains only, never a password or a
    full address of an unknown account; best effort, never fails the request."""
    try:
        bus = request.app.state.context.orchestrator.event_bus
        await bus.publish(name, {**data, "client": client_address(request)}, distributed=False)
    except Exception as exc:  # noqa: BLE001 - best-effort event; failure is logged and never fails the request
        logger.debug("user event {} not published: {}", name, exc)


def _registration_mode(request: Request) -> RegistrationMode:
    """The registration mode from the running settings (open, approval or invite only; PAI-SEC-016)."""
    return mode_from_settings(getattr(getattr(request.app.state, "context", None), "running_settings", None))


def _register_attempts(request: Request) -> ResetAttempts:
    """Refused or waiting registrations per client address (one per app, created on first use): what stops a script
    from filling the approval queue or trying invite codes. An account that works at once (open registration, a valid
    invite) is not counted, so open registration keeps its old behaviour."""
    state = request.app.state
    attempts: ResetAttempts | None = getattr(state, "register_attempts", None)
    if attempts is None:
        attempts = state.register_attempts = ResetAttempts(
            limit=REGISTER_ATTEMPTS_PER_ADDRESS, window_s=REGISTER_WINDOW_SECONDS
        )
    return attempts


#: HTTP status of each refusal at ``POST /auth/register``.
_REFUSAL_STATUS: dict[RegistrationRefusal, int] = {
    RegistrationRefusal.CLOSED: 403,
    RegistrationRefusal.INVALID_INVITE: 400,
    RegistrationRefusal.TOO_MANY_ATTEMPTS: 429,
}


@router.get("/registration", response_model=RegistrationInfo)
async def registration_info(request: Request) -> RegistrationInfo:
    """Public: how this server takes new accounts, so the sign-up form can ask for an invite code or say that an
    admin approves new accounts."""
    return RegistrationInfo(mode=_registration_mode(request))


# Registrations run one at a time, commit included: "is this the first account?" is a count read, so two
# concurrent first registrations would both see zero and both become admin (ISS-0098). One backend process only.
_REGISTER_LOCK = asyncio.Lock()


@router.post("/register", response_model=TokenResponse | RegistrationPending)
async def register(
    request: Request,
    payload: RegisterRequest,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> TokenResponse | RegistrationPending:
    """Create an account; the first one ever becomes admin.

    200 + token = the account works now (open registration, a valid invite code, or the first account). 202
    :class:`RegistrationPending` = it waits for an admin (no token). 400 ``invalid_invite_code``, 403 registration
    closed, 429 ``too_many_attempts`` (too many tries from this address, or too many accounts already waiting).
    """
    attempts = _register_attempts(request)
    address = client_address(request)  # the real caller behind a trusted proxy (api.trusted_proxies)
    if attempts.locked(address):
        raise HTTPException(429, RegistrationRefusal.TOO_MANY_ATTEMPTS.value)
    try:
        async with _REGISTER_LOCK:
            result = await _register_locked(request, payload, session)
            # Commit before the lock is released, or the next registration still counts zero users.
            await session.commit()
    except HTTPException:
        attempts.failed(address)  # a refusal (bad code, closed, duplicate, queue full) costs a try
        raise
    if not isinstance(result, _PendingCreated):
        return result
    attempts.failed(address)  # a waiting account costs a try too: it is what a script would fill the queue with
    response.status_code = 202
    context = getattr(request.app.state, "context", None)
    user = await session.get(UserModel, result.user_id)
    if user is not None:
        await RegistrationService(session).tell_admins(getattr(context, "notification_feed", None), user)
    return RegistrationPending(email=result.email)


@dataclass(frozen=True)
class _PendingCreated:
    """Internal: an account was stored as pending (the route answers 202 and tells the admins)."""

    user_id: str
    email: str


async def _register_locked(
    request: Request, payload: RegisterRequest, session: AsyncSession
) -> TokenResponse | _PendingCreated:
    """The registration steps; call only while holding ``_REGISTER_LOCK``."""
    tracer = get_tracer()
    email = normalize_email(payload.email)

    async with tracer.span(
        "auth.register",
        # Never log the full email — the domain is enough for
        # debugging without leaking PII to the trace store.
        email_domain=payload.email.split("@")[-1],
    ) as span:
        # 1. First-user check → drives admin auto-promotion. It runs BEFORE the e-mail lookup: while registration is
        #    closed every e-mail gets the same 403, so the endpoint cannot be used to learn which accounts exist
        #    (ISS-0433). Only the bootstrap account is exempt (ISS-0098).
        count_result = await session.execute(select(func.count()).select_from(UserModel))
        is_first_user = count_result.scalar_one() == 0
        span.set_attribute("is_first_user", is_first_user)
        # Who may register and how the account starts (PAI-SEC-016). Also before the e-mail lookup, for the same reason:
        # a closed server or a bad invite code answers the same for every e-mail. An invite code always works and is
        # used up in this transaction; the bootstrap account is always active.
        registrations = RegistrationService(session)
        mode = _registration_mode(request)
        span.set_attribute("registration_mode", mode.value)
        span.set_attribute("with_invite", bool(payload.invite_code))
        try:
            admission = await registrations.admit(
                mode=mode, email=email, invite_code=payload.invite_code, is_first_user=is_first_user
            )
        except RegistrationRefusedError as refused:
            span.set_attribute("outcome", f"refused:{refused.refusal.name.lower()}")
            raise HTTPException(_REFUSAL_STATUS[refused.refusal], refused.refusal.value) from refused
        span.set_attribute("account_status", admission.status.value)

        # 2. Existing-user check (the caller may register here, so a 409 tells nothing it could not learn by signing up)
        existing = await session.execute(select(UserModel.id).where(func.lower(UserModel.email) == email))
        if existing.scalars().first() is not None:
            span.set_attribute("outcome", "duplicate_email")
            raise HTTPException(409, "Email already registered")

        # 3. Hash password (async — doesn't block the event loop)
        try:
            hashed = await ahash_password(payload.password)
        except ValueError as exc:
            span.set_attribute("outcome", "bad_password")
            span.set_error(str(exc))
            raise HTTPException(400, str(exc)) from exc

        # 4. Create user
        user = UserModel(
            id=str(uuid4()),
            email=email,
            hashed_password=hashed,
            is_admin=_should_be_admin(email, is_first_user),
            status=admission.status.value,
        )
        session.add(user)
        try:
            await session.flush()
        except IntegrityError as exc:
            span.set_attribute("outcome", "duplicate_email")
            raise HTTPException(409, "Email already registered") from exc
        if admission.invite is not None:
            await registrations.use_invite(admission.invite, user.id)

        # Built-in plugins an admin marked "Enabled for new users" (pai.plugins.policies), same transaction.
        defaults = await apply_new_account_defaults(getattr(request.app.state, "context", None), session, user.id)
        span.set_attribute("default_plugins", defaults)
        span.set_attribute("user_id", user.id)
        span.set_attribute("is_admin", user.is_admin)
        span.set_attribute("outcome", "created")
        await _announce(
            request,
            "user.registered",
            user_id=user.id,
            is_admin=user.is_admin,
            email_domain=payload.email.split("@")[-1],
            status=admission.status.value,
        )
        if admission.status is AccountStatus.PENDING:
            return _PendingCreated(user_id=user.id, email=user.email)

        # 5. Issue token
        token = create_access_token(user.id)
        return TokenResponse(
            access_token=token,
            user_id=user.id,
            email=user.email,
            is_admin=user.is_admin,
        )


# ============================================================
# Login
# ============================================================


def _login_throttle(request: Request) -> LoginThrottle:
    """The app's failed-login counter (one per app, created on first use)."""
    state = request.app.state
    throttle: LoginThrottle | None = getattr(state, "login_throttle", None)
    if throttle is None:
        throttle = state.login_throttle = LoginThrottle()
    return throttle


LOGIN_COOKIE = "access_token"


def _issue_login(request: Request, response: Response, user: UserModel) -> TokenResponse:
    """The login token (and cookie) for ``user``, once every factor was checked."""
    token = create_access_token(user.id)
    response.set_cookie(
        key=LOGIN_COOKIE,
        value=token,
        httponly=True,
        secure=True,  # HTTPS only
        # Strict: a page on another site, even a sibling subdomain, never gets the cookie sent along (ISS-0443). The
        # web pages are same-origin; a link from elsewhere lands on a page that signs in with its stored token.
        samesite="strict",
        max_age=60 * 60,  # 1 hour; align with JWT expiration
        path="/",
    )
    context = getattr(request.app.state, "context", None)
    return TokenResponse(
        access_token=token,
        user_id=user.id,
        email=user.email,
        is_admin=user.is_admin,
        two_factor_setup_required=bool(user.is_admin and admins_must_use_two_factor(context) and not is_enabled(user)),
    )


_DUMMY_HASH: str | None = None


async def _dummy_password_hash() -> str:
    """A bcrypt hash of a random password, made once (same cost as real hashes): what an unknown e-mail is checked
    against so its login takes as long as a wrong password. A race only makes two equivalent hashes."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = await ahash_password(secrets.token_urlsafe(24))
    return _DUMMY_HASH


@router.post("/login", response_model=TokenResponse | TwoFactorChallenge)
async def login(
    request: Request,
    payload: LoginRequest,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> TokenResponse | TwoFactorChallenge:
    tracer = get_tracer()

    email = normalize_email(payload.email)
    logger.debug("Login attempt")

    throttle = _login_throttle(request)
    address = client_address(request)
    wait = throttle.retry_after(address, email)
    if wait:
        logger.warning("Login throttled for address {} (retry in {}s)", address, wait)
        raise HTTPException(
            429, "Too many failed sign-in attempts. Try again later.", headers={"Retry-After": str(wait)}
        )

    async with tracer.span(
        "auth.login",
        email_domain=payload.email.split("@")[-1],
    ) as span:
        # 1. Look up user
        result = await session.execute(select(UserModel).where(func.lower(UserModel.email) == email))
        user = result.scalars().first()

        if user is None:
            logger.warning("Login failed: no account for e-mail domain {}", payload.email.rsplit("@", 1)[-1])
            # Do not leak "email not registered" to the client —
            # same 401 as wrong-password — but DO record it in the
            # trace so operators can debug.
            span.set_attribute("outcome", "user_not_found")
            # Spend the same bcrypt time as a wrong password, so the answer's timing does not say which e-mails
            # have an account (ISS-0433). The result is ignored.
            await averify_password(payload.password, await _dummy_password_hash())
            throttle.failed(address, email)
            await _announce(
                request, "user.login_failed", reason="unknown account", email_domain=payload.email.split("@")[-1]
            )
            raise HTTPException(401, "Invalid email or password")

        span.set_attribute("user_id", user.id)

        # 2. Verify password (async, None-safe)
        matched = await averify_password(payload.password, user.hashed_password)
        if not matched:
            span.set_attribute("outcome", "wrong_password")
            throttle.failed(address, email)
            await _announce(request, "user.login_failed", reason="wrong password", user_id=user.id)
            # Also flag the specific case where the DB row has no hash,
            # which means the seed script wrote to the wrong column.
            if not user.hashed_password:
                span.set_attribute("hash_missing", True)
            raise HTTPException(401, "Invalid email or password")

        # 3. Self-heal admin flag if PAI_ADMIN_EMAILS was added after
        #    the row was created.
        if not user.is_admin and normalize_email(user.email) in _admin_emails():
            user.is_admin = True
            await session.flush()
            span.set_attribute("promoted_to_admin", True)

        span.set_attribute("is_admin", user.is_admin)
        throttle.succeeded(address, email)

        if user.status == AccountStatus.PENDING:
            # Right password, but an admin has not approved the account yet (PAI-SEC-016): no token, no challenge.
            span.set_attribute("outcome", "account_pending")
            raise HTTPException(403, RegistrationRefusal.ACCOUNT_PENDING.value)

        if is_enabled(user):
            # The password alone is not enough: hand back a short-lived challenge, never a login token (PAI-SEC-014).
            span.set_attribute("outcome", "two_factor_challenge")
            await _announce(request, "user.login_challenge", user_id=user.id)
            return TwoFactorChallenge(
                challenge_token=create_challenge_token(user.id),
                methods=[CodeKind.TOTP, CodeKind.RECOVERY],
                expires_in=int(CHALLENGE_TTL.total_seconds()),
                email=user.email,
            )

        span.set_attribute("outcome", "success")
        await _announce(request, "user.login", user_id=user.id, is_admin=user.is_admin)
        return _issue_login(request, response, user)


@router.post("/login/two-factor", response_model=TokenResponse)
async def login_two_factor(
    request: Request,
    payload: TwoFactorLoginRequest,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Second step of sign-in: the challenge from ``POST /auth/login`` and a 6-digit code from the authenticator app
    or one unused recovery code. Wrong code = 401 ``invalid_code``; five wrong codes for the account within 5 minutes
    = 429 ``too_many_attempts``; an expired or forged challenge = 401 ``challenge_expired`` (sign in again)."""
    tracer = get_tracer()
    async with tracer.span("auth.login_two_factor") as span:
        claims = decode_challenge_token(payload.challenge_token)
        if claims is None:
            span.set_attribute("outcome", "bad_challenge")
            raise HTTPException(401, TwoFactorRefusal.CHALLENGE_EXPIRED.value)
        user_id, issued_at = claims
        span.set_attribute("user_id", user_id)
        state = two_factor_for(request.app.state.context)
        if state.attempts.locked(user_id):
            span.set_attribute("outcome", "locked")
            raise HTTPException(429, TwoFactorRefusal.TOO_MANY_ATTEMPTS.value)

        user = (await session.execute(select(UserModel).where(UserModel.id == user_id))).scalars().first()
        # A challenge from before a password change / admin reset, or for an account that no longer uses two-step
        # verification, is void: sign in again.
        if user is None or not is_enabled(user) or issued_at < int(user.tokens_valid_after or 0):
            span.set_attribute("outcome", "stale_challenge")
            raise HTTPException(401, TwoFactorRefusal.CHALLENGE_EXPIRED.value)

        now = state.now()
        if sign_in_locked_for(user, now):
            span.set_attribute("outcome", "locked_persistent")
            raise HTTPException(429, TwoFactorRefusal.TOO_MANY_ATTEMPTS.value)

        kind = check_code(user, payload.code, now)
        if kind is None:
            used_up = state.attempts.failed(user.id)
            locked_for = record_wrong_sign_in_code(user, now)
            await session.commit()
            span.set_attribute("outcome", "wrong_code")
            await _announce(request, "user.login_failed", reason="wrong two-step code", user_id=user.id)
            if locked_for:
                logger.warning("Two-step sign-in of user {} locked for {} s after wrong codes", user.id, locked_for)
                _audit_auth(
                    request.app.state.context,
                    AuditEventType.TWO_FACTOR_LOCKED,
                    user.id,
                    "too many wrong two-step codes",
                    locked_seconds=locked_for,
                    failures=int(user.two_factor_failures or 0),
                    client=client_address(request),
                )
            if used_up or locked_for:
                raise HTTPException(429, TwoFactorRefusal.TOO_MANY_ATTEMPTS.value)
            raise HTTPException(401, TwoFactorRefusal.INVALID_CODE.value)

        clear_sign_in_failures(user)
        await session.commit()
        state.attempts.succeeded(user.id)
        span.set_attribute("outcome", "success")
        span.set_attribute("code_kind", kind.value)
        if kind is CodeKind.RECOVERY:
            logger.info("Sign-in with a recovery code (user {}, {} left)", user.id, len(user.two_factor_recovery or []))
        await _announce(request, "user.login", user_id=user.id, is_admin=user.is_admin, two_factor=kind.value)
        return _issue_login(request, response, user)


# ============================================================
# Reset password with an admin-issued code (PAI-SEC-013)
# ============================================================


@router.post("/reset-password", response_model=ResetPasswordResponse)
async def reset_password(
    request: Request,
    payload: ResetPasswordRequest,
    session: AsyncSession = Depends(get_db),
) -> ResetPasswordResponse:
    """Choose a new password with the one-time code an admin issued for this account.

    Every wrong answer (unknown e-mail, wrong, used or expired code) is the same 400 ``invalid_or_expired_code``;
    five wrong tries for one e-mail in 15 minutes give 429 ``too_many_attempts`` and void the current code. Success
    ends the account's older sessions, like a password change.
    """
    context = request.app.state.context
    resets = password_resets_for(context)
    email = normalize_email(payload.email)
    if resets.attempts.locked(email):
        raise HTTPException(429, ResetRefusal.TOO_MANY_ATTEMPTS.value)

    user = (await session.execute(select(UserModel).where(func.lower(UserModel.email) == email))).scalars().first()
    user_id = user.id if user is not None else "-"
    stored = user.password_reset_hash if user is not None else None
    expires_at = (user.password_reset_expires_at or 0) if user is not None else 0
    # Compare even for an unknown account so the timing says nothing about which e-mails exist.
    matched = code_matches(user_id, payload.code, stored) and resets.now() < expires_at
    if user is None or not matched:
        used_up = resets.attempts.failed(email)
        if used_up and user is not None and user.password_reset_hash is not None:
            user.password_reset_hash, user.password_reset_expires_at = None, None
            await session.commit()
            logger.warning("Password reset code voided after repeated wrong tries (user {})", user.id)
        await _announce(request, "user.password_reset_failed", email_domain=email.rsplit("@", 1)[-1])
        if used_up:
            raise HTTPException(429, ResetRefusal.TOO_MANY_ATTEMPTS.value)
        raise HTTPException(400, ResetRefusal.INVALID_OR_EXPIRED.value)

    try:
        hashed = await ahash_password(payload.new_password)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    user.hashed_password = hashed
    user.password_reset_hash, user.password_reset_expires_at = None, None
    revoke_before_now(user)  # sessions opened with the old password end
    await session.commit()
    login_guard_for(context).forget(user.id)
    resets.attempts.succeeded(email)
    _login_throttle(request).succeeded(client_address(request), email)
    logger.info("Password reset with an admin-issued code (user {})", user.id)
    await _announce(request, "user.password_reset", user_id=user.id)
    return ResetPasswordResponse()


_LOGIN_HTML = Path(__file__).resolve().parent.parent / "user" / "login.html"


@router.get("/login", response_class=HTMLResponse)
async def login_panel(request: Request) -> HTMLResponse:
    if not _LOGIN_HTML.exists():
        return HTMLResponse(
            f"<h1>Login panel not installed</h1><p>Expected file: {_LOGIN_HTML}</p>",
            status_code=500,
        )
    page = stamp_look(_LOGIN_HTML.read_text(encoding="utf-8"), look_of_app(request.app))
    return user_page_response(request, page, cache_control="no-cache")


# ============================================================
# Me
# ============================================================


# ============================================================
# Sign out (ISS-0443)
# ============================================================


def _request_token(request: Request) -> str | None:
    """The login token this request was authenticated with: the bearer header, else the cookie."""
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        return header[len("Bearer ") :].strip() or None
    return request.cookies.get(LOGIN_COOKIE) or None


def _clear_login_cookie(response: Response) -> None:
    response.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True, samesite="strict")


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    request: Request,
    response: Response,
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> LogoutResponse:
    """Sign out: the token of THIS request stops working at once (its id is kept until it would have expired) and the
    cookie is cleared. Other sessions of the account keep working (``POST /auth/logout-all`` ends them)."""
    token = _request_token(request)
    revoked = bool(token) and await revoke_login_token(request.app.state.context, session, user_id, token or "")
    await session.commit()
    _clear_login_cookie(response)
    await _announce(request, "user.logout", user_id=user_id, revoked=revoked)
    return LogoutResponse(revoked=revoked)


@router.post("/logout-all", response_model=LogoutResponse)
async def logout_all(
    request: Request,
    response: Response,
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> LogoutResponse:
    """Sign out everywhere: every login token of the account issued before now stops working, this one included
    (the same mechanism as a password change). Audited."""
    user = await session.get(UserModel, user_id)
    if user is None:
        raise HTTPException(404, "User not found")
    revoke_before_now(user)
    await session.commit()  # committed BEFORE the cache is dropped, or a lookup in between re-caches the old value
    context = request.app.state.context
    login_guard_for(context).forget(user_id)
    token = _request_token(request)
    if token:  # the current token may share the revocation second: end it by its id as well
        await revoke_login_token(context, session, user_id, token)
        await session.commit()
    _clear_login_cookie(response)
    _audit_auth(context, AuditEventType.SESSIONS_ENDED, user_id, "signed out everywhere")
    await _announce(request, "user.logout_all", user_id=user_id)
    return LogoutResponse(revoked=True)


def _audit_auth(context: Any, event: AuditEventType, user_id: str, reason: str, **metadata: Any) -> None:
    """Record a sign-in security event in the audit log (never a token, password or code)."""
    try:
        audit = context.orchestrator.security_manager.audit_logger
    except AttributeError:
        logger.warning("audit log unavailable; {} for user {} not recorded", event.value, user_id)
        return
    audit.record(event, user_id=user_id, capability="account.session", allowed=True, reason=reason, metadata=metadata)


@router.get("/me", response_model=MeResponse)
async def me(
    user_id: str = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> MeResponse:
    tracer = get_tracer()

    async with tracer.span("auth.me", user_id=user_id) as span:
        result = await session.execute(select(UserModel).where(UserModel.id == user_id))
        user = result.scalar_one_or_none()
        if user is None:
            span.set_attribute("outcome", "not_found")
            raise HTTPException(404, "User not found")

        span.set_attribute("outcome", "success")
        return MeResponse(
            id=user.id,
            email=user.email,
            is_admin=user.is_admin,
            created_at=user.created_at.isoformat() if user.created_at else None,
            display_name=user.display_name,
            timezone=user.timezone,
            locale=user.locale,
        )


# ============================================================
# Stream tickets (ISS-0442)
# ============================================================


class StreamTicketResponse(BaseModel):
    """A single-use ticket that opens ONE stream (WebSocket or SSE) as ``?ticket=``."""

    ticket: str
    expires_in: int


@router.post("/stream-ticket", response_model=StreamTicketResponse)
async def stream_ticket(request: Request, user_id: str = Depends(get_current_user)) -> StreamTicketResponse:
    """Trade the login token (header or cookie) for a 60-second, single-use stream ticket, so a browser's
    ``new WebSocket()`` / ``new EventSource()`` never carries the login token in its URL. A device credential cannot ask
    for one (``device_path_allowed`` refuses this path), and a ticket dies with its login (password change, deletion).
    """
    token = getattr(request.state, "token", None)
    if not token or getattr(request.state, "device_scope", None) or decode_access_token(token) != user_id:
        raise HTTPException(403, "A stream ticket needs a signed-in login")
    ticket = issue_stream_ticket(request.app.state.context, user_id, token)
    return StreamTicketResponse(ticket=ticket, expires_in=int(STREAM_TICKET_TTL_S))
