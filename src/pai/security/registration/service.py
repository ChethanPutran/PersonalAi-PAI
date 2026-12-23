"""Registration on the database (PAI-SEC-016): admit a new account, issue and revoke invites, approve a waiting
account, list both for the admin and tell the admins someone is waiting.

The rules are in :mod:`pai.security.registration.rules`; SQL is in the user and invite repositories. Nothing here
commits: the route that owns the request's session does, so the user row, the invite it used and the plugin defaults
land in one transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from pai.common.enums.account import AccountStatus, RegistrationMode
from pai.notifications.feed import NewNotification, NotificationKind, NotificationLevel, SubjectType
from pai.security.registration.models import (
    ApprovedAccount,
    InviteView,
    IssuedInvite,
    NewInviteRequest,
    PendingAccount,
    RegistrationsOverview,
)
from pai.security.registration.rules import (
    MAX_PENDING_ACCOUNTS,
    RegistrationRefusal,
    generate_invite_code,
    hash_invite_code,
    invite_fits_email,
    invite_state,
    status_without_invite,
)
from pai.storage.models import RegistrationInviteModel, UserModel
from pai.storage.repositories.invite import InviteRepository
from pai.storage.repositories.user import UserRepository


class RegistrationRefusedError(Exception):
    """The account must not be created (or approved); ``refusal`` is the API detail."""

    def __init__(self, refusal: RegistrationRefusal) -> None:
        super().__init__(refusal.value)
        self.refusal = refusal


class AccountNotPendingError(LookupError):
    """Approve was asked for an account that does not exist or is not waiting."""


class NotificationSink(Protocol):
    """What the service needs from the notification feed."""

    async def record(self, entry: NewNotification) -> object: ...


@dataclass(frozen=True)
class Admission:
    """How a new account starts: its status and the invite it uses up (if any)."""

    status: AccountStatus
    invite: RegistrationInviteModel | None = None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(moment: datetime) -> datetime:
    """SQLite hands back naive datetimes for ``DateTime(timezone=True)`` columns; they were written in UTC."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


class RegistrationService:
    """Registration decisions that need the database, on one request's session."""

    def __init__(self, session: AsyncSession, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self._session = session
        self._users = UserRepository(session)
        self._invites = InviteRepository(session)
        self._clock = clock

    async def admit(
        self, *, mode: RegistrationMode, email: str, invite_code: str | None, is_first_user: bool
    ) -> Admission:
        """Decide whether ``email`` may register and how its account starts.

        Raises:
            RegistrationRefusedError: closed without a code, a code that does not work (unknown, used, expired, for
                another address), or the approval queue is full.
        """
        if invite_code:
            invite = await self._invites.get_by_hash(hash_invite_code(invite_code))
            usable = (
                invite is not None
                and invite.used_at is None
                and _as_utc(invite.expires_at) > self._clock()
                and invite_fits_email(invite.email, email)
            )
            if invite is None or not usable:
                raise RegistrationRefusedError(RegistrationRefusal.INVALID_INVITE)
            return Admission(status=AccountStatus.ACTIVE, invite=invite)
        status = status_without_invite(mode, is_first_user=is_first_user)
        if status is None:
            raise RegistrationRefusedError(RegistrationRefusal.CLOSED)
        if status is AccountStatus.PENDING and await self._users.count_with_status(status) >= MAX_PENDING_ACCOUNTS:
            raise RegistrationRefusedError(RegistrationRefusal.TOO_MANY_ATTEMPTS)
        return Admission(status=status)

    async def use_invite(self, invite: RegistrationInviteModel, user_id: str) -> None:
        """Mark the invite as used by the new account (same transaction as the account)."""
        invite.used_at = self._clock()
        invite.used_by = user_id
        await self._session.flush()

    async def issue_invite(self, request: NewInviteRequest, *, created_by: str, default_days: int) -> IssuedInvite:
        """A new invite; the code is in the answer only."""
        code = generate_invite_code()
        invite = await self._invites.add(
            code_hash=hash_invite_code(code),
            email=request.email.strip().lower() if request.email else None,
            note=(request.note or "").strip() or None,
            created_by=created_by,
            expires_at=self._clock() + timedelta(days=request.days or default_days),
        )
        return IssuedInvite(code=code, invite=self._view(invite, {}))

    async def revoke_invite(self, invite_id: str) -> bool:
        """Delete an unused invite; ``False`` when there is none (a used invite is kept as the record of who joined)."""
        invite = await self._invites.get(invite_id)
        if invite is None or invite.used_at is not None:
            return False
        await self._invites.delete(invite)
        return True

    async def approve(self, user_id: str) -> ApprovedAccount:
        """Let a waiting account sign in.

        Raises:
            AccountNotPendingError: no such account, or it is not waiting.
        """
        user = await self._users.get(user_id)
        if user is None or user.status != AccountStatus.PENDING:
            raise AccountNotPendingError(user_id)
        user.status = AccountStatus.ACTIVE.value
        await self._session.flush()
        return ApprovedAccount(id=user.id, email=user.email)

    async def overview(self, *, mode: RegistrationMode, invite_code_days: int) -> RegistrationsOverview:
        """Who waits and the recent invites, for the admin page."""
        pending = await self._users.list_with_status(AccountStatus.PENDING.value)
        invites = await self._invites.list_recent()
        emails = await self._users.emails_of([i.used_by for i in invites if i.used_by])
        return RegistrationsOverview(
            mode=mode,
            invite_code_days=invite_code_days,
            max_pending=MAX_PENDING_ACCOUNTS,
            pending=[PendingAccount(id=u.id, email=u.email, created_at=_as_utc(u.created_at)) for u in pending],
            invites=[self._view(i, emails) for i in invites],
        )

    async def tell_admins(self, feed: NotificationSink | None, user: UserModel) -> None:
        """Put "waiting for approval" in every admin's notification feed. Best effort: the account is stored, and the
        admin panel lists it whatever happens here."""
        if feed is None:
            return
        try:
            admin_ids = await self._users.admin_ids()
        except Exception as exc:  # noqa: BLE001 - no admin list: no feed entries this time, the account stands
            logger.warning("registration: cannot list admins to notify: {}", exc)
            return
        for admin_id in admin_ids:
            try:
                await feed.record(
                    NewNotification(
                        user_id=admin_id,
                        kind=NotificationKind.REGISTRATION,
                        level=NotificationLevel.ATTENTION,
                        title="New account waiting for approval",
                        body=f"{user.email} registered. Approve or reject it in the admin panel (Registrations).",
                        subject_type=SubjectType.USER,
                        subject_id=user.id,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - one admin's feed failing must not stop the others
                logger.warning("registration: feed entry for admin {} failed: {}", admin_id, exc)

    def _view(self, invite: RegistrationInviteModel, emails: dict[str, str]) -> InviteView:
        expires_at = _as_utc(invite.expires_at)
        used_at = _as_utc(invite.used_at) if invite.used_at is not None else None
        return InviteView(
            id=invite.id,
            email=invite.email,
            note=invite.note,
            created_by=invite.created_by,
            created_at=_as_utc(invite.created_at),
            expires_at=expires_at,
            used_at=used_at,
            used_by=invite.used_by,
            used_by_email=emails.get(invite.used_by) if invite.used_by else None,
            state=invite_state(expires_at=expires_at, used_at=used_at, now=self._clock()),
        )
