"""A voice conversation SHOWS approval prompts; it never accepts a spoken 'yes' (Origin.VOICE)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_session import Harness, ScriptedRunner, cfg

from pai.voice.models import ApprovalRequested, ApprovalResolved, InputText
from pai.voice.providers.fake import FakeTTS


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
    base = {
        "task_id": "t1",
        "user_id": "u1",
        "session_id": "chat1",
        "capability": "shell.exec",
        "reason": "runs a command",
        "requested_by_device": "dev1",
        "confirmation": {
            "capability": "shell.exec",
            "risk": "high",
            "allowed_scopes": ["once"],
            "parameters_summary": [],
        },
    }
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
    assert "rm -rf" not in e.model_dump_json()  # raw parameters are never sent


@pytest.mark.parametrize(
    "change", [{"user_id": "other"}, {"session_id": "other-chat"}, {"requested_by_device": "dev2"}]
)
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
    assert h.runner.calls == ["yes, approve it"]  # went to the assistant as ordinary text
    assert not h.of(ApprovalResolved)  # nothing was resolved by saying it


def test_the_voice_package_has_no_way_to_approve():
    root = Path(__import__("pai.voice").voice.__file__).parent
    for f in root.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert "/confirm" not in text and ".resume(" not in text and "grant_from_confirmation" not in text, f.name


class WaitingRunner(ScriptedRunner):
    """A turn that asks for an approval and goes on only once it was answered."""

    def __init__(self):
        super().__init__(chunks=("Done. ",))
        self.asked, self.answered = asyncio.Event(), asyncio.Event()

    async def run_turn(self, **kw):
        self.asked.set()
        await self.answered.wait()
        return await super().run_turn(**kw)


@pytest.mark.parametrize("spoken", [True, False])
async def test_an_unanswered_approval_is_mentioned_aloud_when_steps_are_spoken(spoken):
    bus, runner = FakeBus(), WaitingRunner()
    config = cfg(approval_reminder_seconds=0.1, approval_reminder_text="Please approve on the screen.")
    tts = FakeTTS(ms_per_char=1, chunk_ms=40)
    harness = Harness(runner=runner, config=config, event_bus=bus, tts=tts, spoken_status=spoken)
    await harness.session.start()
    await harness.session.on_message(InputText(text="run it"))
    await runner.asked.wait()
    await bus.deliver("task.confirmation_requested", req())
    await harness.settle(0.05)
    assert not harness.tts.calls  # not at once: the user may already be answering
    await harness.settle(0.4)  # after 0.1 s and again 0.2 s later
    said = [t for t in harness.tts.calls if "approve" in t]
    assert len(said) == (2 if spoken else 0)
    assert not any("shell" in t for t in said)  # what it is about stays on the screen
    await bus.deliver("task.confirmation_resolved", {**req(), "outcome": "approved"})
    runner.answered.set()
    await harness.settle(0.6)
    assert len([t for t in harness.tts.calls if "approve" in t]) == len(said)  # answered: no more reminders
    assert any("Done" in t for t in harness.tts.calls)
    await harness.session.close()


async def test_no_reminder_when_answered_in_time_or_switched_off():
    for config, answer in ((cfg(approval_reminder_seconds=0.2), True), (cfg(approval_reminder_seconds=0), False)):
        bus, runner = FakeBus(), WaitingRunner()
        harness = Harness(runner=runner, config=config, event_bus=bus, spoken_status=True)
        await harness.session.start()
        await harness.session.on_message(InputText(text="run it"))
        await runner.asked.wait()
        await bus.deliver("task.confirmation_requested", req())
        if answer:
            await bus.deliver("task.confirmation_resolved", {**req(), "outcome": "denied"})
        await harness.settle(0.4)
        assert not harness.tts.calls
        await harness.session.close()
