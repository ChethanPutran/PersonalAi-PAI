"""Voice auto mode (PAI-BIP-010 phase D): engines as ServiceProviders, failover before the first audio / at stream open."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from pai.common.provider import (
    CircuitState,
    ProviderChain,
    ProviderFailure,
    ProviderMode,
    ReadinessState,
)
from pai.config.models.voice import STT_FAMILY, TTS_FAMILY, VoiceConfig
from pai.voice.providers.airouter import AIRouterTTS
from pai.voice.providers.chain import ChainSTT, ChainTTS, stt_engine, tts_engine
from pai.voice.providers.errors import VoiceConfigurationError, VoiceProviderError
from pai.voice.providers.factory import create_stt, create_tts
from pai.voice.providers.fake import FakeSTT, FakeTTS
from pai.voice.providers.openai_tts import OpenAITTS
from pai.voice.service import VoiceService

SECRET = "sk-very-secret-value"


# ------------------------------------------------------------------------------------------------------------ stubs


class FailingSTT:
    """Cannot open a stream: raises the given failure kind."""

    supports_partials = True

    def __init__(self, name: str, failure: ProviderFailure | None) -> None:
        self.name, self.failure, self.opened = name, failure, 0

    async def open(self, *, sample_rate, language):
        self.opened += 1
        raise VoiceProviderError(f"{self.name} cannot open", failure=self.failure)

    async def aclose(self):
        return None


class ScriptedTTS:
    """Yields `chunks`, then (optionally) fails; or fails before the first chunk."""

    sample_rate = 24000

    def __init__(self, name, *, fail_before=None, chunks=(b"aa", b"bb"), fail_after=None, hang=False):
        self.name = name
        self.fail_before, self.chunks, self.fail_after, self.hang = fail_before, chunks, fail_after, hang
        self.voices: list[str | None] = []
        self.closed_streams = 0
        self.calls = 0

    async def synthesize(self, text, *, voice=None, language=None):
        self.calls += 1
        self.voices.append(voice)
        try:
            if self.hang:
                await asyncio.Event().wait()
            if self.fail_before is not None:
                raise VoiceProviderError(f"{self.name} failed", failure=self.fail_before)
            for c in self.chunks:
                yield c
            if self.fail_after is not None:
                raise VoiceProviderError(f"{self.name} broke mid-segment", failure=self.fail_after)
        finally:
            self.closed_streams += 1

    async def aclose(self):
        return None


def stt_chain(*engines, timeout=5.0, cooldown=60.0):
    chain = ProviderChain(
        STT_FAMILY,
        {e.name: stt_engine(e.name, e) for e in engines},
        [e.name for e in engines],
        timeout_seconds=timeout * len(engines),
        cooldown_seconds=cooldown,
        error_class=VoiceProviderError,
    )
    return ChainSTT(chain, attempt_timeout_seconds=timeout)


def tts_chain(*engines, timeout=5.0, cooldown=60.0):
    chain = ProviderChain(
        TTS_FAMILY,
        {e.name: tts_engine(e.name, e) for e in engines},
        [e.name for e in engines],
        timeout_seconds=timeout * len(engines),
        cooldown_seconds=cooldown,
        error_class=VoiceProviderError,
    )
    return ChainTTS(chain, sample_rate=24000, attempt_timeout_seconds=timeout)


async def collect(gen):
    return [c async for c in gen]


# ------------------------------------------------------------------------------------------------------------ config


def test_auto_without_order_keeps_the_old_choice(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cfg = VoiceConfig.model_validate({"speech_to_text": {"provider": "fake"}, "text_to_speech": {"provider": "fake"}})
    assert isinstance(create_stt(cfg), FakeSTT)
    assert isinstance(create_tts(cfg), FakeTTS)
    assert VoiceConfig().speech_to_text.auto_order is None
    assert VoiceConfig().text_to_speech.auto_order is None


def test_named_provider_ignores_auto_order():
    cfg = VoiceConfig.model_validate(
        {
            "speech_to_text": {"provider": "fake", "auto_order": ["openai_batch", "fake"]},
            "text_to_speech": {"provider": "fake", "auto_order": ["openai", "fake"]},
        }
    )
    assert isinstance(create_stt(cfg), FakeSTT)
    assert isinstance(create_tts(cfg), FakeTTS)


@pytest.mark.parametrize(
    "order",
    [["nope"], ["fake", "fake"], [], ["auto"]],
)
def test_auto_order_validation_rejects_bad_lists(order):
    with pytest.raises(ValidationError):
        VoiceConfig.model_validate({"text_to_speech": {"provider": "auto", "auto_order": order}})
    with pytest.raises(ValidationError):
        VoiceConfig.model_validate({"speech_to_text": {"provider": "auto", "auto_order": order}})


def test_auto_order_schema_lists_only_real_engines():
    schema = VoiceConfig.model_json_schema()
    tts = schema["$defs"]["TextToSpeechConfig"]["properties"]["auto_order"]
    assert tts["x-ordered"] is True and tts["x-provider-family"] == TTS_FAMILY
    items = next(a for a in tts["anyOf"] if a.get("type") == "array")["items"]["enum"]
    assert "auto" not in items and "piper" in items


def test_auto_with_order_builds_the_chain_and_keeps_unbuildable_engines_with_a_reason(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cfg = VoiceConfig.model_validate(
        {
            "speech_to_text": {"provider": "auto", "auto_order": ["openai_batch", "fake"]},
            "text_to_speech": {"provider": "auto", "auto_order": ["openai", "fake"]},
        }
    )
    stt, tts = create_stt(cfg), create_tts(cfg)
    assert isinstance(stt, ChainSTT) and isinstance(tts, ChainTTS)
    assert stt.name == "auto" and tts.sample_rate == cfg.output_sample_rate
    rows = {r.provider: r for r in tts.chain.readiness()}
    assert rows["openai"].state is ReadinessState.MISSING_KEY
    assert rows["openai"].env_var == "OPENAI_API_KEY"
    assert rows["fake"].state is ReadinessState.READY


def test_auto_order_with_nothing_buildable_is_a_configuration_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cfg = VoiceConfig.model_validate({"text_to_speech": {"provider": "auto", "auto_order": ["openai"]}})
    with pytest.raises(VoiceConfigurationError, match="no text-to-speech engine"):
        create_tts(cfg)


# ------------------------------------------------------------------------------------------------------------ STT


async def test_stt_open_fails_over_on_unreachable_and_rate_limited():
    down = FailingSTT("down", ProviderFailure.UNREACHABLE)
    limited = FailingSTT("limited", ProviderFailure.RATE_LIMITED)
    good = FakeSTT(["hello"])
    chain = stt_chain(down, limited, good)
    stream = await chain.open(sample_rate=16000, language=None)
    await stream.push(b"\x00" * 3200)
    assert await stream.finish() == "hello"
    assert down.opened == limited.opened == 1


async def test_stt_does_not_fail_over_on_bad_request():
    bad = FailingSTT("bad", ProviderFailure.BAD_REQUEST)
    good = FakeSTT(["never"])
    with pytest.raises(VoiceProviderError, match="bad cannot open"):
        await stt_chain(bad, good).open(sample_rate=16000, language=None)


async def test_stt_circuit_opens_on_429_and_the_engine_is_skipped():
    limited = FailingSTT("limited", ProviderFailure.RATE_LIMITED)
    chain = stt_chain(limited, FakeSTT(["a", "b"]))
    await chain.open(sample_rate=16000, language=None)
    assert chain.chain.circuit_state("limited") is CircuitState.OPEN
    await chain.open(sample_rate=16000, language=None)
    assert limited.opened == 1  # skipped while cooling down


def test_stt_partials_promised_only_when_every_engine_gives_them():
    class NoPartials(FakeSTT):
        name = "batch"
        supports_partials = False

    assert stt_chain(FakeSTT()).supports_partials is True
    assert stt_chain(FakeSTT(), NoPartials()).supports_partials is False


# ------------------------------------------------------------------------------------------------------------ TTS


async def test_tts_fails_over_before_the_first_chunk_and_the_fallback_gets_its_default_voice():
    first = ScriptedTTS("first", fail_before=ProviderFailure.SERVER_ERROR)
    second = ScriptedTTS("second", chunks=(b"x1", b"x2"))
    chunks = await collect(tts_chain(first, second).synthesize("hi", voice="alloy"))
    assert chunks == [b"x1", b"x2"]
    assert first.voices == ["alloy"]  # the user's voice goes to the first engine only
    assert second.voices == [None]
    assert first.closed_streams == 1


async def test_tts_does_not_fail_over_after_the_first_chunk():
    first = ScriptedTTS("first", chunks=(b"a1",), fail_after=ProviderFailure.SERVER_ERROR)
    second = ScriptedTTS("second")
    got: list[bytes] = []
    with pytest.raises(VoiceProviderError, match="mid-segment"):
        async for c in tts_chain(first, second).synthesize("hi"):
            got.append(c)
    assert got == [b"a1"]
    assert second.calls == 0


async def test_tts_does_not_fail_over_on_bad_request():
    first = ScriptedTTS("first", fail_before=ProviderFailure.BAD_REQUEST)
    second = ScriptedTTS("second")
    with pytest.raises(VoiceProviderError):
        await collect(tts_chain(first, second).synthesize("hi"))
    assert second.calls == 0


async def test_tts_slow_first_chunk_times_out_and_the_stream_is_closed():
    slow = ScriptedTTS("slow", hang=True)
    second = ScriptedTTS("second", chunks=(b"ok",))
    chain = tts_chain(slow, second, timeout=0.05)
    assert await collect(chain.synthesize("hi")) == [b"ok"]
    assert slow.closed_streams == 1


async def test_stt_slow_open_times_out_and_the_next_engine_answers():
    class SlowSTT(FakeSTT):
        name = "slow"

        async def open(self, *, sample_rate, language):
            await asyncio.Event().wait()

    chain = stt_chain(SlowSTT(), FakeSTT(["hi"]), timeout=0.05)
    stream = await chain.open(sample_rate=16000, language=None)
    await stream.push(b"\x00" * 10)
    assert await stream.finish() == "hi"


async def test_tts_cancellation_during_the_chain_closes_the_engine_stream():
    slow = ScriptedTTS("slow", hang=True)
    chain = tts_chain(slow, timeout=30)
    task = asyncio.create_task(collect(chain.synthesize("hi")))
    while slow.calls == 0:
        await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert slow.closed_streams == 1


async def test_tts_empty_segment_yields_nothing():
    assert await collect(tts_chain(ScriptedTTS("e", chunks=())).synthesize("")) == []


# ------------------------------------------------------------------------------------------------------------ kinds


def _tts_with(status: int, cls):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "nope"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    if cls is OpenAITTS:
        return OpenAITTS(api_key=SECRET, api_base="https://api.test/v1", client=client)
    return AIRouterTTS(api_key=SECRET, api_base="https://api.test/v1", model="m", client=client)


@pytest.mark.parametrize("cls", [OpenAITTS, AIRouterTTS])
@pytest.mark.parametrize(
    ("status", "kind"),
    [(429, ProviderFailure.RATE_LIMITED), (500, ProviderFailure.SERVER_ERROR), (401, ProviderFailure.AUTH)],
)
async def test_http_tts_errors_carry_a_failure_kind(cls, status, kind):
    with pytest.raises(VoiceProviderError) as err:
        await collect(_tts_with(status, cls).synthesize("hello"))
    assert err.value.failure is kind
    assert SECRET not in str(err.value)


async def test_unreachable_openai_tts_is_typed():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    tts = OpenAITTS(
        api_key=SECRET, api_base="https://api.test/v1", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(VoiceProviderError) as err:
        await collect(tts.synthesize("hello"))
    assert err.value.failure is ProviderFailure.UNREACHABLE


async def test_a_429_engine_in_the_chain_is_skipped_until_cooldown():
    limited = _tts_with(429, OpenAITTS)
    good = ScriptedTTS("fake", chunks=(b"ok",))
    chain = tts_chain(limited, good)
    assert await collect(chain.synthesize("a")) == [b"ok"]
    assert chain.chain.circuit_state("openai") is CircuitState.OPEN
    rows = {r.provider: r for r in chain.chain.readiness()}
    assert rows["openai"].state is ReadinessState.COOLING_DOWN


# ------------------------------------------------------------------------------------------------------------ service


def test_family_views_named_and_auto_never_contain_a_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    named = VoiceService.build(
        VoiceConfig.model_validate({"speech_to_text": {"provider": "fake"}, "text_to_speech": {"provider": "fake"}}),
        runner=None,
    )
    views = named.family_views()
    assert [v.family for v in views] == [STT_FAMILY, TTS_FAMILY]
    assert all(v.mode is ProviderMode.NAMED and v.active == "fake" and not v.probe_allowed for v in views)
    assert all(v.providers[0].state is ReadinessState.READY for v in views)

    auto = VoiceService.build(
        VoiceConfig.model_validate(
            {
                "speech_to_text": {"provider": "auto", "auto_order": ["openai_batch", "fake"]},
                "text_to_speech": {"provider": "auto", "auto_order": ["openai", "fake"]},
            }
        ),
        runner=None,
    )
    views = auto.family_views()
    assert all(v.mode is ProviderMode.AUTO for v in views)
    assert views[1].order == ["openai", "fake"]
    assert {r.provider for r in views[1].providers} == {"openai", "fake"}
    dumped = json.dumps([v.model_dump(mode="json") for v in views])
    assert SECRET not in dumped
    assert [h.provider for h in auto.health()] == ["auto", "auto"]


def test_family_views_when_voice_is_unavailable_say_why(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    svc = VoiceService.build(
        VoiceConfig.model_validate({"text_to_speech": {"provider": "auto", "auto_order": ["openai"]}}), runner=None
    )
    tts_view = svc.family_views()[1]
    assert tts_view.mode is ProviderMode.NAMED
    assert tts_view.providers[0].state is ReadinessState.UNAVAILABLE
