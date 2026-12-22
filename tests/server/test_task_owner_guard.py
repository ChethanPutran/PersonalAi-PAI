"""A task with no owner belongs to no caller (ISS-0094), and the system-restrictions set has no dead names (ISS-0012)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from pai.api.routes.tasks import _require_owned_task
from pai.security.policies.builtin.system_restrictions import SystemRestrictionsPolicy


class _Tasks:
    def __init__(self, owner: str) -> None:
        self.task = SimpleNamespace(user_id=owner)

    async def get(self, task_id: str):
        return self.task


def _orch(owner: str):
    return SimpleNamespace(task_manager=_Tasks(owner))


@pytest.mark.asyncio
async def test_only_the_owner_gets_the_task() -> None:
    assert (await _require_owned_task("t", "alice", _orch("alice"))).user_id == "alice"
    for owner in ("bob", ""):
        with pytest.raises(HTTPException) as err:
            await _require_owned_task("t", "alice", _orch(owner))
        assert err.value.status_code == 404


def test_system_restrictions_name_only_registrable_permissions() -> None:
    assert not SystemRestrictionsPolicy.BLOCKED  # the old names could never be registered, so they never matched
