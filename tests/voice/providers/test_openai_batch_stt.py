import io
import json
import wave

import httpx
import pytest

from pai.voice.audio import sine
from pai.voice.providers.errors import VoiceProviderError
from pai.voice.providers.openai_stt import OpenAIBatchSTT


def make(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAIBatchSTT(api_key="sk-test", api_base="https://api.test/v1", client=client, **kw)


async def test_posts_wav_multipart_and_returns_text():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["Authorization"]
        captured["body"] = request.content
        return httpx.Response(200, json={"text": "  turn on the light "})

    stt = make(handler)
    stream = await stt.open(sample_rate=16000, language="en")
    await stream.push(sine(300, 100, 16000))
    await stream.push(sine(300, 100, 16000))
    assert [e async for e in stream.partials()] == []          # no partials in batch mode
    assert await stream.finish() == "turn on the light"

    assert captured["url"] == "https://api.test/v1/audio/transcriptions"
    assert captured["auth"] == "Bearer sk-test"
    body = captured["body"]
    assert b'name="model"' in body and b"gpt-4o-transcribe" in body
    assert b'name="language"' in body and b'name="response_format"' in body
    riff = body[body.index(b"RIFF"):]
    with wave.open(io.BytesIO(riff[: 44 + 6400]), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)


async def test_empty_utterance_makes_no_request():
    calls = []
    stt = make(lambda r: calls.append(r) or httpx.Response(200, json={"text": "x"}))
    stream = await stt.open(sample_rate=16000, language=None)
    assert await stream.finish() == ""
    assert calls == []


async def test_http_error_raises_and_bad_json_returns_empty():
    stt = make(lambda r: httpx.Response(404, text="model not installed"))
    stream = await stt.open(sample_rate=16000, language=None)
    await stream.push(sine(300, 50, 16000))
    with pytest.raises(VoiceProviderError, match="HTTP 404"):
        await stream.finish()
    stt = make(lambda r: httpx.Response(200, text="not json"))
    stream = await stt.open(sample_rate=16000, language=None)
    await stream.push(sine(300, 50, 16000))
    assert await stream.finish() == ""


async def test_network_failure_raises():
    def handler(request):
        raise httpx.ConnectError("down")

    stream = await make(handler).open(sample_rate=16000, language=None)
    await stream.push(sine(300, 50, 16000))
    with pytest.raises(VoiceProviderError):
        await stream.finish()


async def test_buffer_is_capped():
    stream = await make(lambda r: httpx.Response(200, json={"text": "ok"})).open(
        sample_rate=16000, language=None)
    for _ in range(400):
        await stream.push(b"\x00\x00" * 16000)                 # 400 s of audio offered
    assert len(stream._buf) <= 16000 * 2 * 120


async def test_whisper_server_provider_uses_its_own_endpoint_and_needs_no_key():
    from pai.config.models.voice import VoiceConfig
    from pai.voice.providers.factory import create_stt

    cfg = VoiceConfig(speech_to_text={"provider": "whisper_server"})
    cfg.speech_to_text.whisper.api_base = "http://pai-whisper:8000/v1"
    stt = create_stt(cfg)
    assert stt.name == "openai_batch" and stt._api_base == "http://pai-whisper:8000/v1"
    assert stt._model == "Systran/faster-whisper-large-v3"
    await stt.aclose()


async def test_live_captions_re_transcribe_the_audio_so_far_and_final_is_still_one_full_pass():
    import asyncio
    sizes = []

    def handler(request: httpx.Request) -> httpx.Response:
        sizes.append(len(request.content))
        return httpx.Response(200, json={"text": f"words{len(sizes)}"})

    stt = make(handler, partial_interval=0.05)
    assert stt.supports_partials is True
    stream = await stt.open(sample_rate=16000, language=None)
    got = []

    async def collect():
        async for ev in stream.partials():
            got.append(ev)

    task = asyncio.create_task(collect())
    for _ in range(4):                                         # 4 x 0.5 s of speech, with a caption between each
        await stream.push(sine(300, 500, 16000))
        await asyncio.sleep(0.15)
    final = await stream.finish()
    await asyncio.wait_for(task, 1)                            # finishing ends the caption loop
    assert got and all(not e.final for e in got)
    assert sizes[:len(got)] == sorted(sizes[:len(got)]) and sizes[1] > sizes[0]   # each caption covers more audio
    assert final == f"words{len(sizes)}"                       # the last request is the full-utterance final


async def test_live_captions_are_off_by_default_and_a_failing_caption_request_is_not_fatal():
    import asyncio
    assert make(lambda r: httpx.Response(200, json={"text": "x"})).supports_partials is False

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="busy")

    stt = make(handler, partial_interval=0.02)
    stream = await stt.open(sample_rate=16000, language=None)
    got = []

    async def collect():
        async for ev in stream.partials():
            got.append(ev)

    task = asyncio.create_task(collect())
    for _ in range(4):                                          # new audio each time, so each tick asks again and fails
        await stream.push(sine(300, 500, 16000))
        await asyncio.sleep(0.08)
    await asyncio.wait_for(task, 1)                             # gave up after the failures, without raising
    assert got == []
    await stream.aclose()
