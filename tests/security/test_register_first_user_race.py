"""ISS-0098: two concurrent first registrations must not both become admin."""

from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

from pai.api.routes import auth


@pytest.mark.asyncio
async def test_registration_lock_serialises_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The handler body never runs twice at once, and the session commits before the lock is released."""
    active = 0
    peak = 0

    async def fake_body(request: object, payload: object, session: object) -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return "ok"

    class FakeSession:
        async def commit(self) -> None:
            assert auth._REGISTER_LOCK.locked()

    monkeypatch.setattr(auth, "_register_locked", fake_body)
    await asyncio.gather(*(auth.register(cast(Any, None), cast(Any, None), cast(Any, FakeSession())) for _ in range(5)))
    assert peak == 1
