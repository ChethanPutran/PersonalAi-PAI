"""Kokoro on the self-hosted speech server: the request it sends, its failures, the install, health and voice choice."""

import json
from collections.abc import Callable
from types import SimpleNamespace

import httpx
import pytest

from pai.config.models.voice import TTSProviderName, VoiceConfig
from pai.config.models.voice_catalog import kokoro_voice_choices
from pai.voice import user_voice, whisper_install
from pai.voice.health import voice_health
from pai.voice.providers.errors import VoiceProviderError
from pai.voice.providers.factory import create_tts
from pai_providers import ProviderFailure

PCM = b"\x01\x00" * 4000


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _config(**tts: object) -> VoiceConfig:
    return VoiceConfig(speech_to_text={"provider": "fake"}, text_to_speech={"provider": "kokoro", **tts})


async def test_kokoro_needs_no_key_and_sends_its_model_voice_and_speed() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=PCM)

    tts = create_tts(_config(kokoro={"speed": 1.2}), client=_client(handler))
    audio = b"".join([c async for c in tts.synthesize("Hello there")])
    _ = [c async for c in tts.synthesize("Namaste", voice="hf_alpha")]
    assert audio == PCM and tts.name == "kokoro"
    assert str(seen[0].url) == "http://pai-whisper:8000/v1/audio/speech"
    assert json.loads(seen[0].content) == {
        "model": "speaches-ai/Kokoro-82M-v1.0-ONNX",
        "voice": "af_heart",
        "input": "Hello there",
        "response_format": "pcm",
        "speed": 1.2,
    }
    assert json.loads(seen[1].content)["voice"] == "hf_alpha"


@pytest.mark.parametrize(
    ("status", "failure"),
    [
        (404, ProviderFailure.NOT_CONFIGURED),  # model not installed: auto mode may use the next engine
        (422, ProviderFailure.BAD_REQUEST),
        (500, ProviderFailure.SERVER_ERROR),
    ],
)
async def test_a_refused_request_is_a_typed_kokoro_error(status: int, failure: ProviderFailure) -> None:
    tts = create_tts(_config(), client=_client(lambda _r: httpx.Response(status, text="no")))
    with pytest.raises(VoiceProviderError, match="Kokoro TTS failed") as err:
        _ = [c async for c in tts.synthesize("Hello")]
    assert err.value.failure is failure


async def test_auto_order_falls_over_from_kokoro_without_its_model_to_the_next_engine() -> None:
    cfg = _config(provider="auto", auto_order=["kokoro", "fake"])
    tts = create_tts(cfg, client=_client(lambda _r: httpx.Response(404, text="not installed locally")))
    assert b"".join([c async for c in tts.synthesize("Hello there")])


@pytest.mark.parametrize(
    ("tts", "installs"),
    [
        ({"provider": "kokoro"}, True),
        ({"provider": "auto", "auto_order": ["kokoro", "piper"]}, True),
        ({"provider": "auto"}, False),
        ({"provider": "piper", "auto_order": ["kokoro"]}, False),
    ],
)
async def test_the_model_is_installed_only_when_kokoro_is_in_use(
    monkeypatch: pytest.MonkeyPatch, tts: dict[str, object], installs: bool
) -> None:
    asked: list[tuple[str, str]] = []

    async def fake_ensure(api_base: str, model: str, api_key: str | None = None) -> str:
        asked.append((api_base, model))
        return "present"

    monkeypatch.setattr(whisper_install, "ensure_whisper_model", fake_ensure)
    note = whisper_install.schedule_kokoro_install(VoiceConfig(text_to_speech=tts))
    for task in list(whisper_install._tasks):
        await task
    assert bool(note) is installs
    assert asked == ([("http://pai-whisper:8000/v1", "speaches-ai/Kokoro-82M-v1.0-ONNX")] if installs else [])


async def test_health_is_down_when_the_kokoro_server_does_not_answer() -> None:
    service = SimpleNamespace(available=True, unavailable_reason="", active_sessions=0, stt=None)
    down = await voice_health(service, _config(), _client(lambda _r: httpx.Response(503)))
    up = await voice_health(service, _config(), _client(lambda _r: httpx.Response(200)))
    assert down["ok"] is False and down["kokoro_server"]["error"] == "HTTP 503"
    assert up["ok"] is True and up["kokoro_server"]["model"] == "speaches-ai/Kokoro-82M-v1.0-ONNX"


def test_a_user_can_pick_and_preview_every_kokoro_voice() -> None:
    values = [c["value"] for c in kokoro_voice_choices()]
    labels = {c["value"]: c["label"] for c in kokoro_voice_choices()}
    assert len(values) == len(set(values)) == 54
    assert labels["bm_george"] == "George, male, British English" and labels["hf_alpha"] == "Alpha, female, Hindi"
    service = SimpleNamespace(config=_config(), tts=create_tts(_config()))
    offer = user_voice.describe(service, "hf_alpha")
    assert offer["engine"] == TTSProviderName.KOKORO and offer["preview"] is True
    assert offer["current"] == "hf_alpha" and offer["default"] == "af_heart"
    assert user_voice.usable_choice(service, "en_US-ryan-high") is None  # a Piper voice saved before the switch
