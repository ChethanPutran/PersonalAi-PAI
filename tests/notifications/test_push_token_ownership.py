"""A push token is never moved to another account, and only its owner can delete it (ISS-0113)."""

from __future__ import annotations

import pytest

from pai.notifications.push_service import PushTokenOwnedByAnotherUser, PushTokenRepository
from pai.storage.models import DeviceModel, UserModel

TOKEN = "fcm-token-abcdefgh"


async def _seed(session_factory) -> None:
    async with session_factory() as s:
        for uid in ("alice", "mallory"):
            s.add(UserModel(id=uid, email=f"{uid}@example.com", hashed_password="x"))
        await s.flush()
        for uid in ("alice", "mallory"):
            s.add(DeviceModel(id=f"{uid}-phone", user_id=uid, name="phone", device_type="mobile", platform="android"))
        await s.commit()


@pytest.mark.asyncio
async def test_a_registered_token_cannot_be_taken_over(session_factory) -> None:
    await _seed(session_factory)
    async with session_factory() as s:
        repo = PushTokenRepository(s)
        await repo.upsert(device_id="alice-phone", user_id="alice", token=TOKEN, platform="android")
        await s.commit()
        with pytest.raises(PushTokenOwnedByAnotherUser):
            await repo.upsert(device_id="mallory-phone", user_id="mallory", token=TOKEN, platform="android")
        assert await repo.get_for_user("alice") == [TOKEN]
        assert await repo.get_for_user("mallory") == []
        # the owner may refresh it
        await repo.upsert(device_id="alice-phone", user_id="alice", token=TOKEN, platform="android")


@pytest.mark.asyncio
async def test_only_the_owner_deletes_a_token(session_factory) -> None:
    await _seed(session_factory)
    async with session_factory() as s:
        repo = PushTokenRepository(s)
        await repo.upsert(device_id="alice-phone", user_id="alice", token=TOKEN, platform="android")
        await s.commit()
        assert await repo.delete_token(TOKEN, user_id="mallory", device_id="mallory-phone") is False
        assert await repo.get_for_user("alice") == [TOKEN]
        assert await repo.delete_token(TOKEN, user_id="alice", device_id="alice-phone") is True
