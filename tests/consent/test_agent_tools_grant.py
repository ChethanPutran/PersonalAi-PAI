"""One approval can cover the acting agent's other tools, for this session only."""

from types import SimpleNamespace

import pytest

from pai.common.enums.permission import ConsentScope
from pai.security.consent.models import GrantRequest


def test_grant_request_flag_defaults_off():
    assert GrantRequest().agent_tools is False


@pytest.mark.asyncio
async def test_grant_agent_tools_skips_what_cannot_be_granted(monkeypatch):
    from pai.security.manager import SecurityManager

    made = []

    class Consents:
        async def create_grant(self, **kw):
            made.append(kw["capability"])
            return SimpleNamespace(id="g1", session_id=kw["session_id"])

    class Audit:
        def consent_event(self, *a, **k): ...

    sm = SecurityManager.__new__(SecurityManager)
    sm.audit_logger = Audit()
    monkeypatch.setattr(SecurityManager, "consents", property(lambda self: Consents()))

    async def info_for(**kw):
        cap = kw["capability"]
        scopes = [ConsentScope.ONCE] if cap == "camera.capture" else [ConsentScope.ONCE, ConsentScope.SESSION]
        return SimpleNamespace(plugin_id="p", risk="high", allowed_scopes=scopes)

    sm.confirmation_info_for = info_for

    async def resolve(cap):
        return ("p", None)

    task = SimpleNamespace(
        capability="computer.click",
        device_id="d",
        session_id="s",
        id="t",
        metadata={
            "agent_id": "a",
            "agent_tools": ["computer.click", "computer.observe", "camera.capture", "shell.exec"],
        },
    )
    out = await sm.grant_agent_tools(task, user_id="u", resolve=resolve)
    assert out == ["computer.observe"]  # not itself, not once-only camera, not shell (must pin command)
    assert made == ["computer.observe"]
