"""Device-scoped credentials: what a PAI-managed container holds instead of the owner's password.

A device token is a JWT with ``typ=device`` and ``dev=<device id>``. It is deliberately NOT a login token:

* ``auth.decode_access_token`` returns ``None`` for it, so every route and WebSocket that only knows login
  tokens (chat, tasks, confirmations, agents, voice, terminal, admin, ...) refuses it. Fail closed.
* ``AuthMiddleware`` accepts it only on the paths :func:`device_path_allowed` lists, and only for the one device
  it names. Routes that take a device id in the body call :func:`enforce_device_scope`.

Enrollment (single use) turns a short-lived secret into the first device token; the device then refreshes it
(``POST /devices/token/refresh``) before it expires.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import HTTPException, Request

from pai.common.constants import API_PREFIX
from pai.security.tokens import auth as _auth

DEVICE_TOKEN_TYPE = "device"
DEVICE_TOKEN_TTL = timedelta(days=7)
ENROLLMENT_TTL = timedelta(minutes=15)
ENROLLMENT_PREFIX = "pai_enr_"


def create_device_token(user_id: str, device_id: str, ttl: timedelta = DEVICE_TOKEN_TTL) -> str:
    if not user_id or not device_id:
        raise ValueError("user_id and device_id are required")
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "dev": device_id,
        "typ": DEVICE_TOKEN_TYPE,
        "iat": int(now.timestamp()),
        "exp": int((now + ttl).timestamp()),
    }
    return jwt.encode(payload, _auth._signing_secret(), algorithm=_auth.JWT_ALGORITHM)


def decode_device_token(token: str | None) -> tuple[str, str] | None:
    """``(user_id, device_id)`` of a valid device token, else ``None``. Never raises."""
    if not token or not isinstance(token, str):
        return None
    try:
        claims = jwt.decode(token, _auth._signing_secret(), algorithms=[_auth.JWT_ALGORITHM])
    except jwt.InvalidTokenError:
        return None
    user_id, device_id = claims.get("sub"), claims.get("dev")
    if claims.get("typ") != DEVICE_TOKEN_TYPE or not isinstance(user_id, str) or not isinstance(device_id, str):
        return None
    return (user_id, device_id) if user_id and device_id else None


def device_token_issued_at(token: str | None) -> int:
    """The ``iat`` (epoch seconds) of a device token that :func:`decode_device_token` accepted, else 0 (so it counts
    as issued before any revocation). Never raises."""
    try:
        claims = jwt.decode(token or "", _auth._signing_secret(), algorithms=[_auth.JWT_ALGORITHM])
        return int(claims.get("iat") or 0)
    except (jwt.InvalidTokenError, TypeError, ValueError):
        return 0


# ---- enrollment secrets ---------------------------------------------------------------------------------


def new_enrollment_secret() -> str:
    return ENROLLMENT_PREFIX + secrets.token_urlsafe(32)


def hash_enrollment_secret(secret: str) -> str:
    """Only the hash is stored: a database leak does not hand out working enrollment secrets."""
    return hashlib.sha256(secret.encode()).hexdigest()


# ---- what a device token may call -----------------------------------------------------------------------


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile("^" + re.escape(API_PREFIX) + pattern + "$")


# (method, path pattern); ``{dev}`` is replaced with the token's own device id when matching.
_ALLOWED = (
    ("POST", r"/devices/register"),
    ("POST", r"/devices/token/refresh"),
    ("POST", r"/devices/{dev}/heartbeat"),
    ("POST", r"/devices/{dev}/crash-report"),
    ("POST", r"/devices/{dev}/known-folders"),
    ("GET", r"/devices/{dev}/remote-access"),
    ("GET", r"/account/devices"),
    ("GET", r"/updates/manifest"),  # the signed update manifest relay (read-only; the device verifies the signature)
    ("GET", r"/plugins/catalog"),
    ("GET", r"/plugins/updates"),
    ("GET", r"/plugins/versions-info"),
    ("GET", r"/plugins/operations(/[^/]+)?"),
    ("GET", r"/plugins/[^/]+"),  # one catalog entry (packageUrl + checksum): what an install reads
    ("GET", r"/plugins/[^/]+/(manifest\.json|versions)"),
    ("GET", r"/plugins/artifacts/.+"),
    ("POST", r"/plugins/[^/]+/report-(install|uninstall)"),  # device id is in the body: enforce_device_scope
    ("POST", r"/plugins/device/{dev}/(reconcile|permissions)"),
    ("GET", r"/plugins/device/{dev}/installed"),
    ("GET", r"/plugins/device/{dev}/[^/]+/config"),
    ("GET", r"/transfers/[^/]+(/download)?"),
    ("POST", r"/transfers/[^/]+/(begin|finish|complete|fail)"),
    ("PUT", r"/transfers/[^/]+/chunk"),
)


def device_path_allowed(method: str, path: str, device_id: str) -> bool:
    dev = re.escape(device_id)
    return any(m == method.upper() and _rx(p.replace("{dev}", dev)).match(path) for m, p in _ALLOWED)


def enforce_device_scope(request: Request, device_id: str | None) -> None:
    """403 when the caller holds a device token for a DIFFERENT device than ``device_id`` (no-op for login tokens)."""
    scope = getattr(request.state, "device_scope", None)
    if scope and device_id != scope:
        raise HTTPException(403, "This credential is bound to another device")


def narrow_to_device_scope(request: Request, device_id: str | None) -> str | None:
    """The device id a user-wide listing may cover: a device credential only ever sees its OWN device.

    A login token is unchanged. A device token asking for another device is refused (403); asking for none is
    narrowed to its own, so it cannot read the account's other devices through a listing (ISS-0194).
    """
    scope = getattr(request.state, "device_scope", None)
    if not scope:
        return device_id
    if device_id is not None and device_id != scope:
        raise HTTPException(403, "This credential is bound to another device")
    return str(scope)
