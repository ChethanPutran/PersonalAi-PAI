"""POST /system/actions/execute runs an action AS another user: it is audited and pre-approves nothing (ISS-0438)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from pai.api.routes.system import ActionExecuteRequest, admin_execute_action
from pai.security.audit.view import to_row


class _Admin:
    """Records AdminService.audit calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def audit(self, admin_id: str, action: str, **detail: Any) -> None:
        self.calls.append((admin_id, action, detail))


class _Orchestrator:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    async def execute_action(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError("boom")
        return {"status": "completed"}


def _payload() -> ActionExecuteRequest:
    return ActionExecuteRequest(user_id="victim", capability="shell.exec", parameters={"command": "ls"}, device_id="d1")


async def test_execute_as_user_is_audited_naming_admin_and_user() -> None:
    admin, orch = _Admin(), _Orchestrator()
    ctx = SimpleNamespace(admin=admin, orchestrator=orch)
    out = await admin_execute_action(_payload(), admin_id="admin-1", context=ctx)
    assert out == {"status": "completed"}
    assert admin.calls == [
        ("admin-1", "action_execute", {"target_user": "victim", "capability": "shell.exec", "device": "d1"})
    ]
    # runs through the normal pipeline as that user; nothing in the call can pre-approve it
    assert orch.calls == [
        {"user_id": "victim", "capability": "shell.exec", "params": {"command": "ls"}, "device_id": "d1"}
    ]


async def test_a_failed_action_is_still_audited() -> None:
    admin = _Admin()
    ctx = SimpleNamespace(admin=admin, orchestrator=_Orchestrator(fail=True))
    with pytest.raises(HTTPException) as e:
        await admin_execute_action(_payload(), admin_id="admin-1", context=ctx)
    assert e.value.status_code == 400
    assert [c[1] for c in admin.calls] == ["action_execute"]


def test_the_audit_board_names_the_action() -> None:
    from pai.security.audit.logger import AuditLogger
    from pai.security.audit.models import AuditEventType
    from pai.security.audit.repository import InMemoryAuditRepository
    from pai.security.audit.view import AuditNames

    event = AuditLogger(InMemoryAuditRepository()).record(
        AuditEventType.ADMIN_ACTION, user_id="admin-1", metadata={"action": "action_execute", "target_user": "victim"}
    )
    row = to_row(event, AuditNames({}, {}))
    assert row.action == "Ran an action as a user"
