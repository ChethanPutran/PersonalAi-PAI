"""Admin-issued password reset codes (PAI-SEC-013).

PAI sends no e-mail, so a forgotten password is reset through the admin: the admin asks for a one-time reset code for
the account (``POST /system/users/{id}/password-reset-code``), tells it to the user out of band, and the user chooses
a new password with their e-mail and that code (public ``POST /auth/reset-password``).

Rules kept here, in one place:

* a code is 8 characters from an alphabet without look-alikes (no ``0 O 1 I L``), shown as ``XXXX-XXXX``; the user may
  type it in any case, with or without the dash or spaces;
* only a SHA-256 of ``<user id>:<code>`` is stored (``users.password_reset_hash``) with its expiry
  (``users.password_reset_expires_at``, epoch seconds); the code itself is returned once to the admin and never logged
  or audited;
* a new code replaces the previous one; a code works once and only until it expires
  (``security.authentication.password_reset_code_minutes``, default 30);
* five wrong tries for one e-mail within 15 minutes lock that e-mail out for the rest of the window AND void its
  current code (a guesser cannot keep trying the same code); every wrong answer looks the same, whatever the reason.

State of the failure counter is per process and lost on restart, like the login throttle.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from enum import StrEnum
from typing import TYPE_CHECKING

from pai.config.models.security import DEFAULT_PASSWORD_RESET_CODE_MINUTES as DEFAULT_CODE_MINUTES

if TYPE_CHECKING:
    from pai.app_context import PAIAppContext

#: Look-alike-free alphabet (no 0/O, 1/I/L): 31 symbols, 8 of them = about 40 bits.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
CODE_GROUP = 4
MAX_FAILURES_PER_EMAIL = 5
FAILURE_WINDOW_SECONDS = 15 * 60.0
MAX_TRACKED_EMAILS = 20_000  # bound the memory a flood of random e-mails can take


class ResetRefusal(StrEnum):
    """Why a reset was refused (the API detail strings)."""

    INVALID_OR_EXPIRED = "invalid_or_expired_code"
    TOO_MANY_ATTEMPTS = "too_many_attempts"


def generate_code() -> str:
    """A fresh random code, formatted ``XXXX-XXXX``."""
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    return f"{raw[:CODE_GROUP]}-{raw[CODE_GROUP:]}"


def normalize_code(code: str) -> str:
    """The code as stored for hashing: upper case, without dashes or blanks."""
    return "".join(ch for ch in (code or "").upper() if ch not in "- \t")


def hash_code(user_id: str, code: str) -> str:
    """Hex SHA-256 of ``<user id>:<normalized code>`` (the user id keeps two accounts' hashes apart)."""
    return hashlib.sha256(f"{user_id}:{normalize_code(code)}".encode()).hexdigest()


def code_matches(user_id: str, code: str, stored_hash: str | None) -> bool:
    """Constant-time comparison of a typed code with the stored hash; ``False`` when there is no code."""
    expected = stored_hash or ""
    return hmac.compare_digest(hash_code(user_id, code), expected) and bool(expected)


class ResetAttempts:
    """Sliding-window counter of failed reset tries per e-mail."""

    def __init__(
        self,
        *,
        limit: int = MAX_FAILURES_PER_EMAIL,
        window_s: float = FAILURE_WINDOW_SECONDS,
        max_keys: int = MAX_TRACKED_EMAILS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit, self._window, self._max_keys, self._clock = limit, window_s, max_keys, clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def _window_of(self, email: str) -> deque[float]:
        now = self._clock()
        window = self._failures.get(email)
        if window is None:
            window = self._failures[email] = deque()
            while len(self._failures) > self._max_keys:
                self._failures.popitem(last=False)
        else:
            self._failures.move_to_end(email)
        while window and now - window[0] > self._window:
            window.popleft()
        return window

    def locked(self, email: str) -> bool:
        """True while this e-mail has used up its tries in the current window."""
        return len(self._window_of(email)) >= self._limit

    def failed(self, email: str) -> bool:
        """Count a wrong try; return True when this try used up the last one (the code must then be voided)."""
        window = self._window_of(email)
        window.append(self._clock())
        return len(window) >= self._limit

    def succeeded(self, email: str) -> None:
        self._failures.pop(email, None)


class PasswordResets:
    """The app's reset-code settings and failure counter (one per app)."""

    def __init__(
        self,
        *,
        lifetime_minutes: int = DEFAULT_CODE_MINUTES,
        attempts: ResetAttempts | None = None,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.lifetime_seconds = int(lifetime_minutes) * 60
        self.attempts = attempts or ResetAttempts()
        self.wall_clock = wall_clock

    def now(self) -> int:
        """Current epoch second (the clock expiry is measured with; replaceable in tests)."""
        return int(self.wall_clock())

    def issue(self, user_id: str) -> tuple[str, str, int]:
        """A new code for ``user_id``: ``(code, hash to store, expires_at epoch seconds)``."""
        code = generate_code()
        return code, hash_code(user_id, code), self.now() + self.lifetime_seconds


def password_resets_for(context: PAIAppContext) -> PasswordResets:
    """The app's :class:`PasswordResets` (created with defaults on first use when the context has none)."""
    resets = context.password_resets
    if resets is None:
        resets = PasswordResets()
        context.password_resets = resets
    return resets
