"""Pure registration rules (PAI-SEC-016): no database, no framework.

* The mode comes from two settings: ``security.authentication.allow_registration`` off = ``invite_only``; on with
  ``registration_approval`` = ``approval``; on without it = ``open``.
* An invite code always works (in every mode) and makes the account active at once. A code that was given but does not
  work is refused, never ignored: the person meant to use it.
* Without a code: ``open`` = active, ``approval`` = pending, ``invite_only`` = refused. The very first account of a
  server (the bootstrap admin) is always active.
* Invite codes are 12 characters from the reset-code alphabet (no look-alikes), shown ``XXXX-XXXX-XXXX``: about 60 bits,
  so guessing one through the rate-limited public route is hopeless. Only the SHA-256 of the normalized code is stored.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum

from pai.common.enums.account import AccountStatus, RegistrationMode
from pai.config.models.security import DEFAULT_INVITE_CODE_DAYS, MAX_INVITE_CODE_DAYS
from pai.security.password_reset import CODE_ALPHABET, normalize_code

INVITE_CODE_LENGTH = 12
INVITE_CODE_GROUP = 4
#: Refused or waiting registrations one client address may cause per window (an account that works at once is not
#: counted). The address is the real caller's behind a proxy listed in ``api.trusted_proxies``; behind any other proxy
#: every caller shares one and this becomes a server-wide limit.
REGISTER_ATTEMPTS_PER_ADDRESS = 10
REGISTER_WINDOW_SECONDS = 60 * 60.0
#: Accounts that may wait for approval at once; further sign-ups without a code are refused until the admin decides.
MAX_PENDING_ACCOUNTS = 25


class RegistrationRefusal(StrEnum):
    """Why an account was not created, or why a waiting account cannot sign in (the API ``detail`` strings)."""

    # Kept word for word: clients written before PAI-SEC-016 match this text.
    CLOSED = "Registration is closed on this server"
    INVALID_INVITE = "invalid_invite_code"
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    ACCOUNT_PENDING = "account_pending"


class InviteState(StrEnum):
    """Where an invite stands, for the admin list."""

    ACTIVE = "active"
    USED = "used"
    EXPIRED = "expired"


def mode_from_settings(settings: object) -> RegistrationMode:
    """The registration mode from the running settings (a nested ``dict``). Unreadable settings give the defaults
    (registration open, no approval), so a missing value never locks people out."""
    security = settings.get("security") if isinstance(settings, Mapping) else None
    authentication = security.get("authentication") if isinstance(security, Mapping) else None
    if not isinstance(authentication, Mapping):
        return RegistrationMode.OPEN
    if not bool(authentication.get("allow_registration", True)):
        return RegistrationMode.INVITE_ONLY
    if bool(authentication.get("registration_approval", False)):
        return RegistrationMode.APPROVAL
    return RegistrationMode.OPEN


def invite_days_from_settings(settings: object) -> int:
    """``security.authentication.invite_code_days`` from the running settings, kept inside its allowed range."""
    security = settings.get("security") if isinstance(settings, Mapping) else None
    authentication = security.get("authentication") if isinstance(security, Mapping) else None
    raw = authentication.get("invite_code_days") if isinstance(authentication, Mapping) else None
    days = raw if isinstance(raw, int) and not isinstance(raw, bool) else DEFAULT_INVITE_CODE_DAYS
    return min(max(days, 1), MAX_INVITE_CODE_DAYS)


def status_without_invite(mode: RegistrationMode, *, is_first_user: bool) -> AccountStatus | None:
    """The starting status of an account registered without an invite code; ``None`` = registration refused."""
    if is_first_user or mode is RegistrationMode.OPEN:
        return AccountStatus.ACTIVE
    if mode is RegistrationMode.APPROVAL:
        return AccountStatus.PENDING
    return None


def generate_invite_code() -> str:
    """A fresh random invite code, formatted ``XXXX-XXXX-XXXX``."""
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))
    return "-".join(raw[i : i + INVITE_CODE_GROUP] for i in range(0, INVITE_CODE_LENGTH, INVITE_CODE_GROUP))


def hash_invite_code(code: str) -> str:
    """Hex SHA-256 of the normalized code (any case, dashes and blanks ignored). Looked up by equality: the code has
    enough entropy that the hash itself gives nothing away and no per-row salt is needed."""
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()


def invite_state(*, expires_at: datetime, used_at: datetime | None, now: datetime) -> InviteState:
    """Used beats expired: the admin wants to see that a code was used even after it would have run out."""
    if used_at is not None:
        return InviteState.USED
    return InviteState.EXPIRED if now >= expires_at else InviteState.ACTIVE


def invite_fits_email(invite_email: str | None, email: str) -> bool:
    """An invite limited to one address works only for that address (both already normalized)."""
    return invite_email is None or invite_email == email
