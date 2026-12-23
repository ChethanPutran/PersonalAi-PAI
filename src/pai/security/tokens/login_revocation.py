"""A login token dies with its account's credentials (F-SEC-A7).

A login token is a signed JWT (7 days by default): nothing in it says the password changed or the account was deleted
since. Two facts decide whether it still counts, both read from the ``users`` table:

* the user must still exist (a deleted account's token used to keep creating rows and reading list routes), and must
  not be waiting for admin approval (PAI-SEC-016: such an account is never handed a token, so one that shows up is
  refused like a deleted account's);
* the token must not have been issued before the user's ``tokens_valid_after`` (epoch seconds), which a password
  change or an admin password reset sets to "now". Every token issued before that second is dead; one issued in the same
  second or later (the fresh token a password change hands back, a new login) works. An old token minted in the very
  second of the change therefore survives: a one second window.

A positive answer is remembered for a short time so a client's steady stream of calls does not cost a lookup each;
changing the password or deleting the account calls :meth:`forget`, so the old token stops working at once on this
server process.

One token can also be ended on its own (``POST /auth/logout``, ISS-0443): login tokens carry a random ``jti`` and a
signed-out one is kept in ``revoked_login_tokens`` until it would have expired. This process refuses it at once; another
process of the same server notices within :data:`POSITIVE_TTL_SECONDS` (its "not revoked" answer is cached that long).
A token from before tokens carried a ``jti`` cannot be ended alone: "sign out everywhere" (``tokens_valid_after``) ends
it.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

POSITIVE_TTL_SECONDS = 30.0
MAX_ENTRIES = 4096

#: ``user_id -> (the user exists, tokens_valid_after epoch seconds or 0)``
StateOf = Callable[[str], Awaitable[tuple[bool, int]]]
#: ``jti -> True when that token was signed out``
RevokedOf = Callable[[str], Awaitable[bool]]


async def _never_revoked(_jti: str) -> bool:
    return False


class LoginTokenGuard:
    def __init__(
        self,
        state_of: StateOf,
        *,
        revoked_of: RevokedOf = _never_revoked,
        ttl: float = POSITIVE_TTL_SECONDS,
        max_entries: int = MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._state_of = state_of
        self._ttl, self._max, self._clock = ttl, max_entries, clock
        self._known: dict[str, tuple[int, float]] = {}  # user_id -> (valid_after, valid until)
        self._revoked_of = revoked_of
        self._jti_ok: dict[str, float] = {}  # jti -> "not revoked" remembered until
        self._revoked: dict[str, float] = {}  # jti -> its token's expiry (epoch): signed out in THIS process

    async def is_current(self, user_id: str, issued_at: int) -> bool:
        """True while a token issued at ``issued_at`` (epoch seconds) for ``user_id`` may be used. Raises whatever the
        lookup raises: the caller decides what an unavailable check means (it must never let the call through)."""
        now = self._clock()
        hit = self._known.get(user_id)
        if hit is not None and hit[1] > now:
            valid_after = hit[0]
        else:
            exists, valid_after = await self._state_of(user_id)
            if not exists:
                self._known.pop(user_id, None)
                return False  # the account is gone
            self._known[user_id] = (valid_after, now + self._ttl)
            while len(self._known) > self._max:
                self._known.pop(next(iter(self._known)))  # oldest first (dicts keep insertion order)
        return issued_at >= valid_after

    async def jti_is_current(self, jti: str) -> bool:
        """False once the token with this ``jti`` was signed out. Raises whatever the lookup raises (fail closed)."""
        if jti in self._revoked:
            return False
        now = self._clock()
        until = self._jti_ok.get(jti)
        if until is not None and until > now:
            return True
        if await self._revoked_of(jti):
            self._jti_ok.pop(jti, None)
            return False
        self._jti_ok[jti] = now + self._ttl
        while len(self._jti_ok) > self._max:
            self._jti_ok.pop(next(iter(self._jti_ok)))
        return True

    def mark_revoked(self, jti: str, expires_at: int) -> None:
        """Refuse ``jti`` at once in this process (the caller also stores it); expired entries are dropped."""
        wall = time.time()
        for old in [k for k, exp in self._revoked.items() if exp < wall]:
            self._revoked.pop(old, None)
        self._revoked[jti] = float(expires_at)
        self._jti_ok.pop(jti, None)

    def forget(self, user_id: str) -> None:
        self._known.pop(user_id, None)


def make_state_of(session_factory: Any) -> StateOf:
    """The guard's lookup against the ``users`` table."""
    from pai.common.enums.account import AccountStatus
    from pai.storage.models import UserModel

    async def state_of(user_id: str) -> tuple[bool, int]:
        async with session_factory() as session:
            row = await session.get(UserModel, user_id)
            if row is None or row.status == AccountStatus.PENDING:
                return False, 0
            return True, int(getattr(row, "tokens_valid_after", 0) or 0)

    return state_of


def make_revoked_of(session_factory: Any) -> RevokedOf:
    """The guard's lookup against ``revoked_login_tokens``."""
    from pai.storage.models import RevokedLoginTokenModel

    async def revoked_of(jti: str) -> bool:
        async with session_factory() as session:
            return await session.get(RevokedLoginTokenModel, jti) is not None

    return revoked_of


def login_guard_for(context: Any) -> LoginTokenGuard:
    """The app's guard (created on first use from the app's database)."""
    guard = getattr(context, "login_guard", None)
    if guard is None:
        guard = LoginTokenGuard(
            make_state_of(context.database.factory), revoked_of=make_revoked_of(context.database.factory)
        )
        context.login_guard = guard
    return guard


async def login_token_is_current(context: Any, user_id: str, token: str) -> bool:
    """False for a token that predates a password change or belongs to a deleted account. Fails CLOSED: when the
    check cannot be made it returns False (a WebSocket then closes as unauthorized)."""
    from pai.security.tokens.auth import login_token_claims

    issued_at, jti, _exp = login_token_claims(token)
    try:
        guard = login_guard_for(context)
        if not await guard.is_current(user_id, issued_at):
            return False
        return jti is None or await guard.jti_is_current(jti)
    except Exception:  # noqa: BLE001
        return False


async def revoke_login_token(context: Any, session: Any, user_id: str, token: str) -> bool:
    """End ONE login token (sign out): store its ``jti`` until it would expire and refuse it at once here. Expired
    rows are pruned in the same transaction (the caller commits). Returns False for a token without a ``jti`` (issued
    before they had one): only "sign out everywhere" ends it."""
    from sqlalchemy import delete

    from pai.security.tokens.auth import login_token_claims
    from pai.storage.models import RevokedLoginTokenModel

    _iat, jti, exp = login_token_claims(token)
    if jti is None:
        return False
    now = int(datetime.now(UTC).timestamp())
    await session.execute(delete(RevokedLoginTokenModel).where(RevokedLoginTokenModel.expires_at < now))
    if await session.get(RevokedLoginTokenModel, jti) is None:
        session.add(RevokedLoginTokenModel(jti=jti, user_id=user_id, expires_at=exp or now))
    login_guard_for(context).mark_revoked(jti, exp or now)
    return True


def revoke_before_now(user: Any) -> int:
    """Set ``user.tokens_valid_after`` to the current second (the caller commits) and return it."""
    now = int(datetime.now(UTC).timestamp())
    user.tokens_valid_after = now
    return now


async def authenticate_login_token(context: Any, token: str | None) -> str | None:
    """The user id of a usable LOGIN token, else None: the one check every WebSocket that takes ``?token=`` runs.

    Decodes the token (signature, expiry, no ``typ``: device and two-factor tokens are refused) AND applies
    :func:`login_token_is_current`, so a token issued before a password change, or of a deleted account, is refused
    there too (ISS-0429: the voice and task-stream sockets used to decode only). Never raises.
    """
    if not token:
        return None
    from pai.security.tokens.auth import decode_access_token

    try:
        user_id = decode_access_token(token)
    except Exception:  # noqa: BLE001 - a malformed token is simply not a login
        return None
    if user_id is None or not await login_token_is_current(context, user_id, token):
        return None
    return user_id
