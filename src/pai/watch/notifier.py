"""Tell the user: a push to every device of theirs that has a token."""
from __future__ import annotations

from typing import Any, Dict

from loguru import logger

from pai.notifications.push_service import PushService, PushTokenRepository


class PushNotifier:
    def __init__(self, *, push_service: PushService, session_factory: Any, devices: Any) -> None:
        self._push = push_service
        self._sf = session_factory
        self._devices = devices

    async def notify(self, user_id: str, title: str, body: str, data: Dict[str, Any]) -> None:
        if not self._push or not self._push.enabled:
            logger.info("watch notification (push is not configured): {} - {}", title, body)
            return
        tokens: list[str] = []
        async with self._sf() as session:
            repo = PushTokenRepository(session)
            for d in await self._devices.list_devices(user_id):
                tokens.extend(await repo.get_for_device(d.id))
        if not tokens:
            logger.info("watch notification: user {} has no push tokens", user_id)
            return
        await self._push.send(sorted(set(tokens)), title, body, data)
