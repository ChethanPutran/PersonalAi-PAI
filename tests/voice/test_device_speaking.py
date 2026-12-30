"""The user's device speaks the reply: the session sends text, follows the playback and takes over when it fails."""

import asyncio

import pytest

from pai.config.models.voice import VoiceConfig
from pai.voice.models import (
    AssistantAudioStart,
    AssistantInterrupted,
    AssistantSpeak,
    AssistantSpeakEnd,
    AssistantTextDone,
    InputSpeech,
    InputText,
    OutputProgress,
    ResponseCancel,
    ServerEvent,
    SessionUpdate,
    SpeechPlace,
    VoiceState,
)
from pai.voice.providers.fake import FakeSTT, FakeTTS
from pai.voice.session import TurnOutcome, VoiceSession

ON_DEVICE = SessionUpdate(speaking=SpeechPlace.DEVICE)
REPLY = ("The first meeting starts at nine. ", "The second one starts at eleven. ", "Lunch is free today.")


class RecordingTTS(FakeTTS):
    def __init__(self) -> None:
        super().__init__(ms_per_char=1, chunk_ms=20)
        self.said: list[str] = []

    async def synthesize(self, text: str, **kw: object):
        self.said.append(text)
        async for pcm in super().synthesize(text, **kw):
            yield pcm


class Call:
    def __init__(self) -> None:
        self.events: list[ServerEvent] = []
        self.audio = 0
        self.tts = RecordingTTS()
        self.heard_before_cut: list[str] = []
        self.session = VoiceSession(
            config=VoiceConfig(),
            stt=FakeSTT(["x"]),
            tts=self.tts,
            runner=self,
            user_id="u1",
            chat_session_id="c1",
            device_id=None,
            send_event=self._event,
            send_audio=self._audio,
        )

    async def _event(self, event: ServerEvent) -> None:
        self.events.append(event)

    async def _audio(self, pcm: bytes) -> None:
        self.audio += len(pcm)

    async def run_turn(self, *, sink, **_: object) -> TurnOutcome:
        for part in REPLY:
            await sink.on_delta(part)
        return TurnOutcome(reply="".join(REPLY))

    async def on_interrupted(self, *, spoken_text: str, **_: object) -> None:
        self.heard_before_cut.append(spoken_text)

    def of(self, kind: type) -> list:
        return [e for e in self.events if isinstance(e, kind)]

    async def until(self, kind: type) -> None:
        async with asyncio.timeout(5):
            while not self.of(kind):
                await asyncio.sleep(0.005)

    async def ask(self) -> str:
        """Ask something and wait until the whole reply was sent to the device. Returns the response id."""
        await self.session.on_message(ON_DEVICE)
        await self.session.on_message(InputText(text="what is on today"))
        await self.until(AssistantSpeakEnd)
        return self.of(AssistantSpeakEnd)[0].response_id


@pytest.fixture
async def call():
    c = Call()
    await c.session.start()
    yield c
    await c.session.close()


async def test_the_reply_goes_to_the_device_as_text_and_the_turn_ends_when_it_was_played(call: Call) -> None:
    response = await call.ask()
    sent = call.of(AssistantSpeak)
    assert [s.segment for s in sent] == list(range(len(sent)))
    assert " ".join(s.text for s in sent) == "".join(REPLY)
    assert call.session.state == VoiceState.THINKING, "nothing is heard yet"

    await call.session.on_message(OutputProgress(response_id=response, begun=1))
    assert call.session.state == VoiceState.SPEAKING and not call.of(AssistantTextDone)
    await call.session.on_message(OutputProgress(response_id=response, begun=len(sent), done=True))
    await call.until(AssistantTextDone)
    assert call.audio == 0 and not call.of(AssistantAudioStart) and call.tts.said == []


async def test_cutting_in_keeps_only_what_was_heard(call: Call) -> None:
    response = await call.ask()
    first = call.of(AssistantSpeak)[0].text
    await call.session.on_message(OutputProgress(response_id=response, begun=1))
    await call.session.on_message(ResponseCancel())
    assert call.heard_before_cut == [first]
    assert call.of(AssistantInterrupted)[0].spoken_text == first
    await call.session.on_message(OutputProgress(response_id=response, begun=3, done=True))  # too late
    assert call.session.state == VoiceState.IDLE


async def test_the_server_speaks_the_rest_when_the_device_gives_up(call: Call) -> None:
    response = await call.ask()
    sent = [s.text for s in call.of(AssistantSpeak)]
    await call.session.on_message(OutputProgress(response_id=response, begun=1))
    await call.session.on_message(SessionUpdate(speaking=SpeechPlace.SERVER))
    await call.until(AssistantTextDone)
    assert call.tts.said == sent[1:] and call.audio > 0


async def test_words_spoken_by_the_device_are_known_as_an_echo(call: Call) -> None:
    response = await call.ask()
    await call.session.on_message(OutputProgress(response_id=response, begun=1))
    await call.session.on_message(InputSpeech(text="first meeting starts at nine"))
    assert not call.of(AssistantInterrupted)


async def test_a_device_that_goes_silent_does_not_hold_the_turn(call: Call, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pai.voice.session._DevicePlayback.longest_seconds", 0.02)
    await call.ask()
    await call.until(AssistantTextDone)


async def test_progress_claims_are_bounded_by_what_was_sent(call: Call) -> None:
    response = await call.ask()
    await call.session.on_message(OutputProgress(response_id="someone-else", begun=9, done=True))
    assert call.session.state == VoiceState.THINKING
    await call.session.on_message(OutputProgress(response_id=response, begun=9999))
    assert call.session._turn is not None
    assert call.session._turn.spoken == [s.text for s in call.of(AssistantSpeak)]
