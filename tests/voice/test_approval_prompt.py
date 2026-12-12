"""A voice conversation SHOWS approval prompts; it never accepts a spoken 'yes' (Origin.VOICE)."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from pai.voice.models import ApprovalRequested, ApprovalResolved, InputText
from test_session import Harness  # noqa: E402  (tests/voice is on sys.path: same folder)


class FakeBus:
    def __init__(self):
        self.subs, self.gone = {}, []

    async def subscribe(self, pattern, handler):
        sid = f"s{len(self.subs)}"
        self.subs[sid] = (pattern, handler)
        return sid

    async def unsubscribe(self, sid):
        self.gone.append(sid)

    async def deliver(self, pattern, data):
        for p, h in list(self.subs.values()):
            if p == pattern:
                await h(SimpleNamespace(data=data))


def req(**kw):
    base = {"task_id": "t1", "user_id": "u1", "session_id": "chat1", "capability": "shell.exec", "reason": "runs a command",
            "requested_by_device": "dev1", "confirmation": {"capability": "shell.exec", "risk": "high",
                                                             "allowed_scopes": ["once"], "parameters_summary": []}}
    base.update(kw)
    return base


@pytest.fixture
async def h():
    bus = FakeBus()
    harness = Harness(event_bus=bus)
    harness.bus = bus
    await harness.session.start()
    yield harness
    await harness.session.close()


async def test_prompt_for_this_conversation_reaches_the_client_with_only_the_masked_summary(h):
    await h.bus.deliver("task.confirmation_requested", {**req(), "parameters": {"command": "rm -rf /secret"}})
    (e,) = h.of(ApprovalRequested)
    assert e.task_id == "t1" and e.capability == "shell.exec" and e.confirmation["risk"] == "high"
    assert "rm -rf" not in e.model_dump_json()                       # raw parameters are never sent


@pytest.mark.parametrize("change", [{"user_id": "other"}, {"session_id": "other-chat"}, {"requested_by_device": "dev2"}])
async def test_other_users_conversations_and_devices_get_nothing(h, change):
    await h.bus.deliver("task.confirmation_requested", req(**change))
    await h.bus.deliver("task.confirmation_resolved", {**req(**change), "outcome": "approved"})
    assert not h.of(ApprovalRequested) and not h.of(ApprovalResolved)


async def test_answered_elsewhere_closes_the_prompt_and_close_unsubscribes(h):
    await h.bus.deliver("task.confirmation_resolved", {**req(), "outcome": "denied"})
    (e,) = h.of(ApprovalResolved)
    assert (e.task_id, e.outcome) == ("t1", "denied")
    await h.session.close()
    assert sorted(h.bus.gone) == sorted(h.bus.subs)


async def test_a_spoken_yes_is_only_a_message_never_an_approval(h):
    await h.bus.deliver("task.confirmation_requested", req())
    await h.session.on_message(InputText(text="yes, approve it"))
    await h.settle()
    assert h.runner.calls == ["yes, approve it"]                      # went to the assistant as ordinary text
    assert not h.of(ApprovalResolved)                                 # nothing was resolved by saying it


def test_the_voice_package_has_no_way_to_approve():
    root = Path(__import__("pai.voice").voice.__file__).parent
    for f in root.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert "/confirm" not in text and ".resume(" not in text and "grant_from_confirmation" not in text, f.name
