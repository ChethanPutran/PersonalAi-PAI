"""Firebase Cloud Messaging wrapper."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from datetime import UTC
from typing import Any, cast

from sqlalchemy import delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from pai.notifications.push_models import PushTokenModel

logger = logging.getLogger(__name__)

# The same event (same subject, same status, same text) is pushed once per window; a retry, a
# replay after reconnect or two code paths reporting one event must not buzz the phone twice.
DEDUP_WINDOW_SECONDS = 60.0
_SUBJECT_KEYS = ("task_id", "schedule_id", "watch_id", "plan_id", "request_id")


def collapse_key(title: str, body: str, data: dict[str, Any] | None) -> str:
    """Identity of one notification: its type, the first subject id it names, its status and text.

    It is also the FCM collapse key, so a device that was offline shows only the latest of a kind.
    """
    d = data or {}
    subject = next((str(d[k]) for k in _SUBJECT_KEYS if d.get(k)), "")
    return "|".join((str(d.get("type", "")), subject, str(d.get("status", "")), title, body))[:200]


class PushService:
    """Wraps firebase-admin. No-ops if unconfigured so the app still boots."""

    def __init__(self) -> None:
        self._ready = False
        self._app = None
        self._recent: dict[tuple[str, tuple[str, ...]], float] = {}
        self.dedup_window = DEDUP_WINDOW_SECONDS
        creds_path = os.environ.get("FIREBASE_CREDENTIALS")
        if not creds_path or not os.path.exists(creds_path):
            logger.warning(
                "FCM disabled: FIREBASE_CREDENTIALS not set or missing (path=%s). Push notifications will not be sent.",
                creds_path,
            )
            return
        try:
            import firebase_admin
            from firebase_admin import credentials

            cred = credentials.Certificate(creds_path)
            if not firebase_admin._apps:
                self._app = firebase_admin.initialize_app(cred)
            else:
                self._app = firebase_admin.get_app()
            self._ready = True
            logger.info("FCM initialized from %s", creds_path)
        except Exception:
            logger.exception("FCM init failed")

    @property
    def enabled(self) -> bool:
        return self._ready

    async def send(
        self,
        tokens: list[str],
        title: str,
        body: str,
        data: dict[str, Any] | None = None,
        *,
        high_priority: bool = True,
    ) -> int:
        """Returns count of successfully delivered notifications.

        An identical notification (see `collapse_key`) to the same tokens inside `dedup_window`
        is not sent again; it answers the count already delivered, so callers do not fall back to
        another channel and send it a second time.
        """
        if not self._ready or not tokens:
            return 0

        key = collapse_key(title, body, data)
        cid = hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:40]  # FCM/APNs ids are short and ASCII
        ident = (key, tuple(sorted(set(tokens))))
        now = time.monotonic()
        for k in [k for k, t in self._recent.items() if now - t > self.dedup_window]:
            del self._recent[k]
        if ident in self._recent:
            logger.info("FCM: duplicate suppressed (title=%r)", title)
            return len(set(tokens))

        from firebase_admin import messaging

        android_cfg = (
            messaging.AndroidConfig(
                priority="high" if high_priority else "normal",
                collapse_key=cid,
                notification=messaging.AndroidNotification(
                    channel_id="pai_reminders",
                    sound="default",
                ),
            )
            if high_priority
            else None
        )

        apns_cfg = messaging.APNSConfig(
            headers={"apns-priority": "10" if high_priority else "5", **({"apns-collapse-id": cid})},
            payload=messaging.APNSPayload(
                aps=messaging.Aps(sound="default", content_available=True),
            ),
        )

        message = messaging.MulticastMessage(
            notification=messaging.Notification(title=title, body=body),
            data={k: str(v) for k, v in (data or {}).items()},
            tokens=tokens,
            android=android_cfg,
            apns=apns_cfg,
        )

        def _send() -> Any:  # firebase_admin ships no type information
            return messaging.send_each_for_multicast(message)

        try:
            resp = await asyncio.to_thread(_send)
            logger.info(
                "FCM: %d/%d delivered (title=%r)",
                resp.success_count,
                len(tokens),
                title,
            )
            if resp.success_count > 0:
                self._recent[ident] = now
            return int(resp.success_count)
        except Exception:
            logger.exception("FCM send failed")
            return 0


class PushTokenOwnedByAnotherUser(ValueError):
    """The push token is already registered to a different account (ISS-0113)."""


class PushTokenRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def upsert(
        self,
        *,
        device_id: str,
        user_id: str,
        token: str,
        platform: str,
    ) -> PushTokenModel:
        from datetime import datetime

        now = datetime.now(UTC)

        existing = (
            await self.session.execute(select(PushTokenModel).where(PushTokenModel.token == token))
        ).scalar_one_or_none()

        if existing is not None:
            if existing.user_id != user_id:
                # A token is never moved to another account: someone holding a leaked token must not capture
                # the owner's notifications. The previous owner unregisters it (or the device is removed) first.
                raise PushTokenOwnedByAnotherUser("push token belongs to another account")
            existing.device_id = device_id
            existing.user_id = user_id
            existing.platform = platform
            existing.last_seen_at = now
            await self.session.flush()
            return existing

        row = PushTokenModel(
            device_id=device_id,
            user_id=user_id,
            token=token,
            platform=platform,
            created_at=now,
            last_seen_at=now,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_for_device(self, device_id: str) -> list[str]:
        result = await self.session.execute(
            select(PushTokenModel.token).where(
                PushTokenModel.device_id == device_id,
            )
        )
        return [r[0] for r in result.all()]

    async def get_for_user(self, user_id: str) -> list[str]:
        result = await self.session.execute(select(PushTokenModel.token).where(PushTokenModel.user_id == user_id))
        return [r[0] for r in result.all()]

    async def delete_token(self, token: str, *, user_id: str, device_id: str) -> bool:
        """Delete the caller's own token for this device; anyone else's token is left alone."""
        result = await self.session.execute(
            delete(PushTokenModel).where(
                PushTokenModel.token == token,
                PushTokenModel.user_id == user_id,
                PushTokenModel.device_id == device_id,
            )
        )
        return cast("CursorResult[Any]", result).rowcount > 0
