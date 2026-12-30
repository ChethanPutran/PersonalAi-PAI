"""Speech turned into text on the user's device: the session takes finished sentences instead of audio."""

import asyncio
import importlib
import time

import pytest
from pydantic import ValidationError

from pai.api.routes.voice import device_speech_models
from pai.config.models.moonshine_catalog import moonshine_catalog
from pai.config.models.voice import VoiceConfig, VoiceLimits
from pai.voice.audio import sine
from pai.voice.models import (
    AssistantTextDone,
    InputSpeech,
    Ping,
    ServerEvent,
    SessionUpdate,
    SpeechPlace,
    SpeechStarted,
    StateChanged,
    TranscriptFinal,
    VoiceState,
    client_message_adapter,
)
from pai.voice.providers.fake import FakeSTT, FakeTTS
from pai.voice.session import TurnOutcome, VoiceSession

RATE = 16000
LOUD = sine(300.0, 800, RATE, amplitude=0.5)
ON_DEVICE = SessionUpdate(listening=SpeechPlace.DEVICE)


class Call:
    """A session with a recorded client and an assistant that always answers the same."""

    def __init__(self, idle_seconds: float = 30.0, reply: str = "The lights are off now.") -> None:
        self.events: list[ServerEvent] = []
        self.asked: list[str] = []
        self.reply = reply
        self.session = VoiceSession(
            config=VoiceConfig(limits=VoiceLimits(idle_timeout_seconds=idle_seconds)),
            stt=FakeSTT(["heard by the server"]),
            tts=FakeTTS(ms_per_char=1, chunk_ms=20),
            runner=self,
            user_id="u1",
            chat_session_id="c1",
            device_id=None,
            send_event=self._event,
            send_audio=self._audio,
            input_sample_rate=RATE,
        )

    async def _event(self, event: ServerEvent) -> None:
        self.events.append(event)

    async def _audio(self, pcm: bytes) -> None: ...

    async def run_turn(self, *, text: str, sink, **_: object) -> TurnOutcome:
        self.asked.append(text)
        await sink.on_delta(self.reply)
        return TurnOutcome(reply=self.reply)

    async def on_interrupted(self, **_: object) -> None: ...

    def of(self, kind: type) -> list:
        return [e for e in self.events if isinstance(e, kind)]

    async def answered(self, times: int = 1) -> None:
        async with asyncio.timeout(5):
            while len(self.of(AssistantTextDone)) < times or self.session._turn is not None:
                await asyncio.sleep(0.005)


@pytest.fixture
async def call():
    c = Call()
    await c.session.start()
    yield c
    await c.session.close()


async def test_a_sentence_heard_on_the_device_is_answered_like_a_transcript(call: Call) -> None:
    await call.session.on_message(ON_DEVICE)
    await call.session.on_message(InputSpeech(text=" turn off the lights ", speech_ms=900, finalize_ms=40))
    await call.answered()
    assert call.asked == ["turn off the lights"]
    assert [e.text for e in call.of(TranscriptFinal)] == ["turn off the lights"]


async def test_microphone_audio_is_ignored_while_the_device_listens_and_used_again_after(call: Call) -> None:
    await call.session.on_message(ON_DEVICE)
    await call.session.on_audio(LOUD)
    assert not call.of(SpeechStarted)
    await call.session.on_message(SessionUpdate(listening=SpeechPlace.SERVER))
    for i in range(0, len(LOUD), 1280):
        await call.session.on_audio(LOUD[i : i + 1280])
    assert len(call.of(SpeechStarted)) == 1


async def test_switching_in_the_middle_of_a_sentence_drops_the_half_heard_part(call: Call) -> None:
    for i in range(0, len(LOUD), 1280):
        await call.session.on_audio(LOUD[i : i + 1280])
    assert call.session.state == VoiceState.LISTENING
    await call.session.on_message(ON_DEVICE)
    assert call.session.state == VoiceState.IDLE and call.session._utt is None and call.asked == []


async def test_the_assistants_own_words_coming_back_are_dropped_and_the_client_is_told(call: Call) -> None:
    await call.session.on_message(ON_DEVICE)
    await call.session.on_message(InputSpeech(text="turn off the lights"))
    await call.answered()
    before = len(call.of(StateChanged))
    await call.session.on_message(InputSpeech(text="the lights are off now"))
    assert call.asked == ["turn off the lights"]
    assert len(call.of(StateChanged)) == before + 1


async def test_pings_keep_a_quiet_call_open_only_while_the_device_listens(call: Call) -> None:
    long_ago = time.monotonic() - 1000
    call.session._last_audio_at = long_ago
    await call.session.on_message(Ping())
    assert call.session._last_audio_at == long_ago
    await call.session.on_message(ON_DEVICE)
    await call.session.on_message(Ping())
    assert call.session._last_audio_at > long_ago


@pytest.mark.parametrize("bad", ['{"type":"input.speech","text":""}', '{"type":"session.update","listening":"cloud"}'])
def test_bad_messages_are_refused(bad: str) -> None:
    with pytest.raises(ValidationError):
        client_message_adapter.validate_json(bad)


async def test_the_app_gets_every_model_with_a_hash_for_each_file() -> None:
    answer = await device_speech_models("u1")
    assert answer.library_version == moonshine_catalog().library_version
    assert {m.id for m in answer.listening} == {m.id for m in moonshine_catalog().listening}
    assert all(len(f.sha256) == 64 and f.size > 0 for m in [*answer.listening, *answer.speaking] for f in m.files)
    assert {v.id for v in answer.speaking} == {v.id for v in moonshine_catalog().speaking}
    assert not answer.speaking[0].id.startswith("kokoro_")  # the fast voices come first


def test_the_models_need_a_login() -> None:
    route = next(
        r for r in importlib.import_module("pai.api.routes.voice").router.routes if r.path.endswith("/device-models")
    )
    assert [d.call.__name__ for d in route.dependant.dependencies] == ["get_current_user"]
