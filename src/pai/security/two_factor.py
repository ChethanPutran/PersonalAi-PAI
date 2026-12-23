"""Two-step verification with time-based one-time codes (TOTP, RFC 6238) (PAI-SEC-014).

An account may turn on two-step verification: after the password, sign-in asks for the 6-digit code an authenticator
app shows (Google Authenticator, 1Password, Aegis ...), or one of ten single-use recovery codes.

Rules kept here, in one place:

* the secret is 20 random bytes made on the server, shown once as base32 (and an ``otpauth://`` link for a QR code)
  while the user sets it up; it is stored ENCRYPTED with ``SECURITY__ENCRYPTION_KEY`` (Fernet, key derived with
  SHA-256) and never returned again once two-step verification is on;
* a code is HMAC-SHA1, 6 digits, 30-second steps; one step of clock drift either way is accepted, and a step that
  was already used is refused (``users.two_factor_last_step``), so a code read over someone's shoulder cannot be
  replayed;
* recovery codes are 10 codes ``XXXX-XXXX`` from the password-reset alphabet; only a SHA-256 of
  ``<user id>:<code>`` is stored and each works once;
* sign-in with the password alone returns a short-lived challenge (a JWT with ``typ=2fa``, 5 minutes) that is NOT a
  login token: ``decode_access_token`` refuses any token with a ``typ``;
* five wrong codes for one account within 5 minutes lock that account's code step for the rest of the window
  (per process, like the login throttle).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

import jwt
from cryptography.fernet import Fernet, InvalidToken
from loguru import logger

from pai.security.encryption import fernet_for
from pai.security.password_reset import CODE_ALPHABET, ResetAttempts, normalize_code
from pai.security.tokens import auth as _auth

if TYPE_CHECKING:
    from pai.app_context import PAIAppContext

ISSUER = "PAI"
SECRET_BYTES = 20  # 160 bits, the RFC 4226 recommendation
DIGITS = 6
STEP_SECONDS = 30
DRIFT_STEPS = 1
RECOVERY_CODE_COUNT = 10
RECOVERY_CODE_LENGTH = 8
CHALLENGE_TTL = timedelta(minutes=5)
CHALLENGE_TOKEN_TYPE = "2fa"
MAX_WRONG_CODES = 5
WRONG_CODE_WINDOW_SECONDS = 5 * 60.0
# Sign-in back-off kept on the account (survives a restart, ISS-0443): every LOCK_EVERY-th wrong code in a row locks
# the code step for BASE_LOCK_SECONDS, doubling with each lock up to MAX_LOCK_SECONDS. A right code resets it.
LOCK_EVERY = 5
BASE_LOCK_SECONDS = 5 * 60
MAX_LOCK_SECONDS = 24 * 60 * 60


class TwoFactorRefusal(StrEnum):
    """Why a two-step request was refused (the API detail strings)."""

    INVALID_CODE = "invalid_code"
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    CHALLENGE_EXPIRED = "challenge_expired"
    NOT_ENABLED = "two_factor_not_enabled"
    ALREADY_ENABLED = "two_factor_already_enabled"
    NO_SETUP = "two_factor_setup_not_started"
    WRONG_PASSWORD = "wrong_password"
    REQUIRED_FOR_ADMINS = "two_factor_required_for_admins"
    SETUP_REQUIRED = "two_factor_setup_required"


class CodeKind(StrEnum):
    """Which kind of code a sign-in used."""

    TOTP = "totp"
    RECOVERY = "recovery"


# ---------------------------------------------------------------------------
# TOTP (RFC 6238 over RFC 4226)
# ---------------------------------------------------------------------------


def new_secret() -> str:
    """A fresh base32 secret (no padding), as authenticator apps expect it."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def _key(secret_b32: str) -> bytes:
    cleaned = "".join(secret_b32.split()).upper()
    return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))


def hotp(secret_b32: str, counter: int, digits: int = DIGITS) -> str:
    """RFC 4226 HOTP value of ``counter`` (HMAC-SHA1, dynamic truncation)."""
    digest = hmac.new(_key(secret_b32), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10**digits)).zfill(digits)


def step_of(now: float) -> int:
    """The 30-second time step ``now`` (epoch seconds) falls in."""
    return int(now) // STEP_SECONDS


def totp(secret_b32: str, now: float, digits: int = DIGITS) -> str:
    """RFC 6238 TOTP code at ``now``."""
    return hotp(secret_b32, step_of(now), digits)


def normalize_totp(code: str) -> str:
    """A typed code without blanks or dashes ("123 456" -> "123456")."""
    return "".join(ch for ch in (code or "") if ch not in "- \t")


def match_totp(secret_b32: str, code: str, now: float, last_step: int | None) -> int | None:
    """The time step ``code`` belongs to (within one step of drift), or ``None``. A step at or before ``last_step``
    (already used) never matches. Constant-time comparison per candidate."""
    typed = normalize_totp(code)
    if len(typed) != DIGITS or not typed.isdigit():
        return None
    current = step_of(now)
    found: int | None = None
    for step in range(current - DRIFT_STEPS, current + DRIFT_STEPS + 1):
        if hmac.compare_digest(hotp(secret_b32, step), typed) and (last_step is None or step > last_step):
            found = step
    return found


def otpauth_uri(secret_b32: str, account: str, issuer: str = ISSUER) -> str:
    """The ``otpauth://totp/...`` link an authenticator app reads from a QR code."""
    label = quote(f"{issuer}:{account}", safe="")
    query = urlencode(
        {"secret": secret_b32, "issuer": issuer, "algorithm": "SHA1", "digits": DIGITS, "period": STEP_SECONDS}
    )
    return f"otpauth://totp/{label}?{query}"


#: QR drawing: one unit per module (the page scales the picture), the four-module quiet zone the QR standard asks for,
#: black on white whatever the page's look, so every phone camera reads it.
QR_BORDER_MODULES = 4


def qr_image(link: str) -> str:
    """The setup ``link`` as a QR code: a ``data:image/svg+xml`` URI, drawn here so the secret never goes to an outside
    QR service. Error correction M (15 %) keeps the code small enough to scan from a screen."""
    import segno  # imported on use: only the setup route needs it

    return str(segno.make(link, error="m").svg_data_uri(scale=1, border=QR_BORDER_MODULES, dark="#000", light="#fff"))


def grouped(secret_b32: str) -> str:
    """The secret in groups of four for typing by hand."""
    return " ".join(secret_b32[i : i + 4] for i in range(0, len(secret_b32), 4))


# ---------------------------------------------------------------------------
# Secret at rest
# ---------------------------------------------------------------------------

def _fernet() -> Fernet:
    return fernet_for("pai-two-factor")


def encrypt_secret(secret_b32: str) -> str:
    """The secret encrypted for the database."""
    return _fernet().encrypt(secret_b32.encode("ascii")).decode("ascii")


def decrypt_secret(stored: str | None) -> str | None:
    """The secret back from the database, or ``None`` (no secret, or it cannot be read with this key)."""
    if not stored:
        return None
    try:
        return _fernet().decrypt(stored.encode("ascii")).decode("ascii")
    except (InvalidToken, ValueError):
        return None


# ---------------------------------------------------------------------------
# Recovery codes
# ---------------------------------------------------------------------------


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """``count`` fresh codes, ``XXXX-XXXX``."""
    half = RECOVERY_CODE_LENGTH // 2
    codes = []
    for _ in range(count):
        raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(RECOVERY_CODE_LENGTH))
        codes.append(f"{raw[:half]}-{raw[half:]}")
    return codes


def hash_recovery_code(user_id: str, code: str) -> str:
    """Hex SHA-256 of ``<user id>:<normalized code>``."""
    return hashlib.sha256(f"{user_id}:{normalize_code(code)}".encode()).hexdigest()


def use_recovery_code(user_id: str, code: str, stored: list[str] | None) -> list[str] | None:
    """The stored hashes without the one ``code`` matches, or ``None`` when it matches none (constant time per
    stored hash)."""
    typed = hash_recovery_code(user_id, code)
    hashes = list(stored or [])
    hit = -1
    for index, value in enumerate(hashes):
        if hmac.compare_digest(typed, value):
            hit = index
    if hit < 0:
        return None
    del hashes[hit]
    return hashes


def looks_like_recovery_code(code: str) -> bool:
    """True for something shaped like a recovery code (8 letters/digits from the alphabet) rather than 6 digits."""
    typed = normalize_code(code)
    return len(typed) == RECOVERY_CODE_LENGTH and all(ch in CODE_ALPHABET for ch in typed)


# ---------------------------------------------------------------------------
# Sign-in challenge
# ---------------------------------------------------------------------------


def create_challenge_token(user_id: str, now: datetime | None = None) -> str:
    """A 5-minute token that only ``POST /auth/login/two-factor`` accepts."""
    issued = now or datetime.now(UTC)
    payload = {
        "sub": user_id,
        "typ": CHALLENGE_TOKEN_TYPE,
        "iat": int(issued.timestamp()),
        "exp": int((issued + CHALLENGE_TTL).timestamp()),
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(payload, _auth._signing_secret(), algorithm=_auth.JWT_ALGORITHM)


def decode_challenge_token(token: str | None) -> tuple[str, int] | None:
    """``(user_id, issued_at)`` of a valid, unexpired challenge, else ``None``. Never raises."""
    if not token or not isinstance(token, str):
        return None
    try:
        claims = jwt.decode(
            token, _auth._signing_secret(), algorithms=[_auth.JWT_ALGORITHM], options={"require": ["exp", "iat"]}
        )
    except jwt.InvalidTokenError:
        return None
    user_id = claims.get("sub")
    if claims.get("typ") != CHALLENGE_TOKEN_TYPE or not isinstance(user_id, str) or not user_id:
        return None
    return user_id, int(claims.get("iat") or 0)


# ---------------------------------------------------------------------------
# App state
# ---------------------------------------------------------------------------


class TwoFactorState:
    """The app's wrong-code counter and clock (one per app)."""

    def __init__(self, *, attempts: ResetAttempts | None = None, wall_clock: Callable[[], float] = time.time) -> None:
        self.attempts = attempts or ResetAttempts(limit=MAX_WRONG_CODES, window_s=WRONG_CODE_WINDOW_SECONDS)
        self.wall_clock = wall_clock

    def now(self) -> float:
        """Current epoch seconds (replaceable in tests)."""
        return self.wall_clock()


def two_factor_for(context: PAIAppContext) -> TwoFactorState:
    """The app's :class:`TwoFactorState` (created on first use)."""
    state: TwoFactorState | None = getattr(context, "two_factor", None)
    if state is None:
        state = TwoFactorState()
        context.two_factor = state
    return state


def admins_must_use_two_factor(context: object) -> bool:
    """``security.authentication.require_two_factor_for_admins`` from the running settings (``False`` when the
    context or the setting is missing; never raises)."""
    settings = getattr(context, "running_settings", None) or {}
    security = settings.get("security") if isinstance(settings, dict) else None
    authentication = (security or {}).get("authentication") if isinstance(security, dict) else None
    return bool((authentication or {}).get("require_two_factor_for_admins", False))


def is_enabled(user: object) -> bool:
    """True when the account has two-step verification on."""
    return bool(getattr(user, "two_factor_enabled_at", None))


def sign_in_locked_for(user: Any, now: float) -> int:
    """Seconds the account's two-step sign-in is still locked for (0 = not locked)."""
    until = int(getattr(user, "two_factor_locked_until", None) or 0)
    return max(0, until - int(now))


def record_wrong_sign_in_code(user: Any, now: float) -> int:
    """Count a wrong code at sign-in on ``user`` (the caller commits). Returns the lock just applied in seconds, or 0.
    Locks 1, 2, 3 ... last 5 min, 10 min, 20 min ... capped at 24 h, so guessing a 6-digit code (3 valid at a time)
    stays far below one success in a lifetime."""
    failures = int(getattr(user, "two_factor_failures", None) or 0) + 1
    user.two_factor_failures = failures
    if failures % LOCK_EVERY:
        return 0
    level = failures // LOCK_EVERY - 1
    seconds = min(MAX_LOCK_SECONDS, BASE_LOCK_SECONDS << min(level, 20))
    user.two_factor_locked_until = int(now) + seconds
    return seconds


def clear_sign_in_failures(user: Any) -> None:
    """A right code: the account's back-off starts again from nothing (the caller commits)."""
    user.two_factor_failures = 0
    user.two_factor_locked_until = None


def check_code(user: Any, code: str, now: float) -> CodeKind | None:
    """Check a typed code against ``user`` (a ``UserModel`` with two-step verification on) and USE it: a TOTP code
    moves ``two_factor_last_step`` forward, a recovery code is struck off. Returns what matched, or ``None``. The
    caller commits and counts a failure."""
    if looks_like_recovery_code(code):
        remaining = use_recovery_code(user.id, code, user.two_factor_recovery)
        if remaining is None:
            return None
        user.two_factor_recovery = remaining
        return CodeKind.RECOVERY
    secret = decrypt_secret(user.two_factor_secret)
    if secret is None:
        logger.error("Two-step secret of user {} cannot be read (SECURITY__ENCRYPTION_KEY changed?)", user.id)
        return None
    step = match_totp(secret, code, now, user.two_factor_last_step)
    if step is None:
        return None
    user.two_factor_last_step = step
    return CodeKind.TOTP
