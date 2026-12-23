"""Authenticate a stream (WebSocket or SSE) without putting the login token in its URL (ISS-0442).

Browsers cannot set headers on ``new WebSocket()`` / ``new EventSource()``, so streams used to take the 7-day login token
as ``?token=``, where proxies, access logs and browser history can record it. Now a stream is authenticated, in order, by:

1. an ``Authorization: Bearer <login token>`` header (native clients and the device agent can send one);
2. ``?ticket=<ticket>``: a single-use, 60-second ticket from ``POST /auth/stream-ticket`` (called WITH the header), stored
   only as a hash (:class:`pai.channels.tickets.TicketStore`) and bound to the user and to the issuing token's ``iat``, so
   a password change or account deletion between issue and use still refuses it;
3. ``?token=<login token>``: DEPRECATED, only while ``security.authentication.allow_token_in_url`` is on (default on, for
   apps and device agents installed before this change).

Every path applies the login revocation check (:mod:`pai.security.tokens.login_revocation`). Never raises.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from loguru import logger

from pai.channels.tickets import TicketStore
from pai.security.tokens.login_revocation import authenticate_login_token, login_guard_for

#: Lifetime of a stream ticket (seconds): long enough to open the connection, too short to be worth stealing.
STREAM_TICKET_TTL_S = 60.0
#: Channel label of a stream ticket: ``login@<iat of the token that asked for it>``.
_CHANNEL_PREFIX = "login@"


def stream_tickets_for(context: Any) -> TicketStore:
    """The app's stream ticket store (created on first use)."""
    store = getattr(context, "stream_tickets", None)
    if store is None:
        store = TicketStore(ttl_s=STREAM_TICKET_TTL_S)
        context.stream_tickets = store
    return store


def issue_stream_ticket(context: Any, user_id: str, token: str) -> str:
    """A single-use ticket for ``user_id``, tied to the login ``token`` the request was authenticated with."""
    from pai.security.tokens.auth import login_token_issued_at

    return stream_tickets_for(context).issue(user_id, f"{_CHANNEL_PREFIX}{login_token_issued_at(token)}")


async def redeem_stream_ticket(context: Any, ticket: str | None) -> str | None:
    """The user id of a valid, unused stream ticket (it is now used up), else None. A ticket whose login was revoked
    after it was issued (password change, account deleted) is refused; a failed check refuses too."""
    if not ticket:
        return None
    found = stream_tickets_for(context).redeem_any(ticket)
    if found is None:
        return None
    user_id, channel = found
    if not channel.startswith(_CHANNEL_PREFIX):
        return None
    try:
        issued_at = int(channel[len(_CHANNEL_PREFIX) :])
        if not await login_guard_for(context).is_current(user_id, issued_at):
            return None
    except Exception as exc:  # noqa: BLE001 - the check could not be made: refuse, never let the stream through
        logger.warning("stream ticket for {}… refused: revocation check failed: {}", user_id[:8], exc)
        return None
    return user_id


def bearer_token(headers: Mapping[str, str]) -> str | None:
    """The token of an ``Authorization: Bearer <token>`` header, else None."""
    value = headers.get("authorization") or headers.get("Authorization") or ""
    if not value.startswith("Bearer "):
        return None
    return value[len("Bearer ") :].strip() or None


def token_in_url_allowed(context: Any) -> bool:
    """``security.authentication.allow_token_in_url`` from the running settings (default True: the deprecated
    ``?token=`` keeps working for clients installed before ISS-0442 unless the owner turns it off)."""
    settings = getattr(context, "running_settings", None)
    security = settings.get("security") if isinstance(settings, dict) else None
    authentication = security.get("authentication") if isinstance(security, dict) else None
    value = authentication.get("allow_token_in_url", True) if isinstance(authentication, dict) else True
    return bool(value)


async def authenticate_stream(
    context: Any, headers: Mapping[str, str], query: Mapping[str, str], *, allow_url_token: bool = True
) -> str | None:
    """The user id a stream request authenticates as (header, then ticket, then the deprecated ``?token=``), else None.

    ``allow_url_token=False`` refuses ``?token=`` whatever the setting says (the SSE task stream).
    """
    header = bearer_token(headers)
    if header:
        return await authenticate_login_token(context, header)
    ticket = query.get("ticket")
    if ticket:
        return await redeem_stream_ticket(context, ticket)
    token = query.get("token")
    if token and allow_url_token and token_in_url_allowed(context):
        return await authenticate_login_token(context, token)
    return None
