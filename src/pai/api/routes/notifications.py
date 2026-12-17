"""The caller's notification feed (the app's bell; design PAI-COM-011).

Owner only: every query is scoped to the signed-in user, and ids that are not theirs are ignored. Reading or marking
read changes nothing else: an approval is still answered in its own dialog, never from here.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from pai.api.dependencies import get_current_user
from pai.notifications.feed import MAX_PAGE, MarkReadIn, MarkReadOut, NotificationFeed, NotificationPage

router = APIRouter(prefix="/notifications", tags=["notifications"])

DEFAULT_PAGE = 50
_OFF = "notification feed is off on this server"


def _feed(request: Request) -> NotificationFeed:
    feed: NotificationFeed | None = getattr(request.app.state.context, "notification_feed", None)
    if feed is None or not feed.enabled:
        raise HTTPException(404, _OFF)
    return feed


@router.get("", response_model=NotificationPage)
async def list_notifications(
    request: Request,
    user_id: str = Depends(get_current_user),
    limit: int = Query(DEFAULT_PAGE, ge=1, le=MAX_PAGE),
    before: datetime | None = Query(None, description="Only entries older than this (the previous page's next_before)"),
) -> NotificationPage:
    """The caller's notifications, newest first, with the unread count."""
    return await _feed(request).page(user_id, limit=limit, before=before)


@router.post("/read", response_model=MarkReadOut)
async def mark_notifications_read(
    payload: MarkReadIn, request: Request, user_id: str = Depends(get_current_user)
) -> MarkReadOut:
    """Mark the given entries (``ids``) or every entry (``all``) read."""
    return await _feed(request).mark_read(user_id, ids=payload.ids, everything=payload.all)
