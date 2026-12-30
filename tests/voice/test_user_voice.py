"""A user's own assistant voice: Piper with several voices, the /voice/voices routes, and the voice a new session starts with."""

import asyncio
import base64
import json
import sys
import threading
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.api.routes import voice as voice_routes
from pai.config.models.voice import VoiceConfig
from pai.server.factory import create_application
from pai.voice import user_voice as uv
from pai.voice.models import SessionUpdate
from pai.voice.providers.fake import FakeSTT
from pai.voice.service import VoiceService
from pai.voice.session import VoiceSession
from tests.server.test_account_and_remote_access_api import signup

# ----------------------------------------------------------------------------- Piper with several voices


class _Chunk:
    def __init__(self, tag: int):
        self.audio_int16_bytes, self.sample_rate = bytes([tag, 0]) * 400, 24000


class _FakeVoice:
    loads: list = []

    def __init__(self, path: str):
        self.tag = len(self.loads) + 1
        self.path = path

    @classmethod
    def load(cls, path: str):
        v = cls(path)
        cls.loads.append(path)
        return v

    def synthesize(self, text: str):
        yield _Chunk(self.tag)


@pytest.fixture
def fake_piper(monkeypatch):
    _FakeVoice.loads = []
    monkeypatch.setitem(sys.modules, "piper", types.SimpleNamespace(PiperVoice=_FakeVoice))
    return _FakeVoice


def _voice_files(folder: Path, *names: str) -> None:
    for n in names:
        (folder / f"{n}.onnx").write_bytes(b"x")
        (folder / f"{n}.onnx.json").write_text("{}")


async def _say(tts, voice=None) -> bytes:
    return b"".join([c async for c in tts.synthesize("hello there", voice=voice)])


async def test_the_first_sentence_already_has_the_chosen_voice(tmp_path, fake_piper):
    """ISS-0504: the default voice began the reply while the chosen one, already on disk, was loading."""
    from pai.voice.providers.piper_tts import PiperTTS

    _voice_files(tmp_path, "en_US-lessac-medium", "en_US-ryan-high")
    tts = PiperTTS(tmp_path / "en_US-lessac-medium.onnx", allowed_voices=["en_US-ryan-high"], max_loaded=2)
    default_audio = await _say(tts)
    assert tts.status("en_US-ryan-high") == "preparing"  # installed, not loaded yet
    first = await _say(tts, "en_US-ryan-high")
    assert first != default_audio
    assert first == await _say(tts, "en_US-ryan-high")
    await tts.aclose()


async def test_the_default_speaks_while_the_chosen_voice_is_downloaded(tmp_path, fake_piper, monkeypatch):
    from pai.voice.providers import local_models
    from pai.voice.providers.piper_tts import PiperTTS

    downloaded = threading.Event()

    def download(folder: str, name: str, *, download: bool) -> Path:
        assert downloaded.wait(5)
        _voice_files(Path(folder), name)
        return Path(folder) / f"{name}.onnx"

    monkeypatch.setattr(local_models, "ensure_piper_voice", download)
    _voice_files(tmp_path, "en_US-lessac-medium")
    tts = PiperTTS(tmp_path / "en_US-lessac-medium.onnx", allowed_voices=["en_US-ryan-high"], auto_download=True)
    default_audio = await _say(tts)
    assert await asyncio.wait_for(_say(tts, "en_US-ryan-high"), 2) == default_audio  # nobody waits for a download
    downloaded.set()
    assert await tts.ready("en_US-ryan-high", timeout=5)
    assert await _say(tts, "en_US-ryan-high") != default_audio
    await tts.aclose()


async def test_a_call_loads_the_voice_when_it_starts_and_when_it_is_changed():
    async def ignore(_: object) -> None: ...

    tts = _ListTTS()
    session = VoiceSession(
        config=VoiceConfig(),
        stt=FakeSTT(["x"]),
        tts=tts,
        runner=None,
        user_id="u1",
        chat_session_id="c1",
        device_id=None,
        voice="en_US-ryan-high",
        send_event=ignore,
        send_audio=ignore,
    )
    await session.start()
    assert tts.prepared == ["en_US-ryan-high"]
    await session.on_message(SessionUpdate(voice="en_US-joe-medium"))
    await session.on_message(SessionUpdate(language="en"))
    assert tts.prepared == ["en_US-ryan-high", "en_US-joe-medium"]
    await session.close()


async def test_a_name_that_is_not_on_offer_never_loads_or_downloads(tmp_path, fake_piper):
    from pai.voice.providers.piper_tts import PiperTTS

    _voice_files(tmp_path, "en_US-lessac-medium", "en_US-evil-medium")
    tts = PiperTTS(tmp_path / "en_US-lessac-medium.onnx", allowed_voices=["en_US-ryan-high"], auto_download=True)
    assert tts.prepare("en_US-evil-medium") is False and tts.status("en_US-evil-medium") == "unavailable"
    assert tts.prepare("../../etc/passwd") is False
    await _say(tts, "en_US-evil-medium")
    assert not any("evil" in p for p in fake_piper.loads)
    await tts.aclose()


async def test_downloads_off_means_a_missing_voice_fails_cleanly_and_the_default_still_speaks(tmp_path, fake_piper):
    from pai.voice.providers.piper_tts import PiperTTS

    _voice_files(tmp_path, "en_US-lessac-medium")
    tts = PiperTTS(tmp_path / "en_US-lessac-medium.onnx", allowed_voices=["en_US-ryan-high"], auto_download=False)
    assert await tts.ready("en_US-ryan-high", timeout=2) is False
    assert tts.status("en_US-ryan-high") == "failed"
    assert await _say(tts, "en_US-ryan-high")  # still speaks, with the default
    await tts.aclose()


async def test_only_max_loaded_extra_voices_stay_in_memory(tmp_path, fake_piper):
    from pai.voice.providers.piper_tts import PiperTTS

    names = ["en_US-lessac-medium", "en_US-ryan-high", "en_US-joe-medium", "en_US-john-medium"]
    _voice_files(tmp_path, *names)
    tts = PiperTTS(tmp_path / f"{names[0]}.onnx", allowed_voices=names[1:], max_loaded=2)
    for n in names[1:]:
        assert await tts.ready(n, timeout=5)
    loaded = [n for n in names if tts.is_loaded(n)]
    assert names[0] in loaded and len(loaded) == 3  # the default + the 2 most recent
    assert not tts.is_loaded("en_US-ryan-high")  # the oldest was unloaded
    await tts.aclose()


# ----------------------------------------------------------------------------- routes


class _ListTTS:
    """Behaves like Piper for the routes: a list of installed voices, `ready`, `status`, `prepare`."""

    name, sample_rate = "piper", 8000

    def __init__(self):
        self.installed, self.prepared, self.spoken = {"en_US-lessac-medium"}, [], []

    def is_installed(self, v):
        return v in self.installed

    def status(self, v):
        return "ready" if v in self.installed else "missing"

    def prepare(self, v):
        self.prepared.append(v)
        return v in self.installed

    async def ready(self, v, timeout=0):
        return v in self.installed

    async def synthesize(self, text, *, voice=None, language=None):
        self.spoken.append(voice)
        yield b"\x01\x00" * 800

    async def aclose(self): ...


def _uid(headers) -> str:
    payload = headers["Authorization"].split()[1].split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sub"]


def _app(tmp_path_factory, *, can_choose=True):
    app = create_application(isolated_config(tmp_path_factory.mktemp("uservoice")))
    ctx = app.state.context
    cfg = VoiceConfig(
        speech_to_text={"provider": "fake"}, text_to_speech={"provider": "piper", "user_can_choose_voice": can_choose}
    )
    tts = _ListTTS()
    ctx.voice = VoiceService(cfg, stt=FakeSTT(["x"]), tts=tts, runner=object())
    return app, ctx, tts


def test_list_choose_and_clear_a_voice(tmp_path_factory):
    app, _ctx, tts = _app(tmp_path_factory)
    with TestClient(app) as client:
        h = signup(client, "voice-a@example.com")
        v = client.get("/api/v1/voice/voices", headers=h).json()
        assert (
            v["engine"] == "piper" and v["can_choose"] and v["chosen"] is None and v["current"] == "en_US-lessac-medium"
        )
        by = {x["value"]: x for x in v["voices"]}
        assert by["en_US-ryan-medium"]["installed"] is False and by["en_US-lessac-medium"]["installed"] is True
        assert "male" in by["en_US-ryan-medium"]["label"] and v["preview"] is True

        r = client.put("/api/v1/voice/voices", json={"voice": "en_US-ryan-medium"}, headers=h)
        assert r.status_code == 200 and r.json()["chosen"] == "en_US-ryan-medium"
        assert tts.prepared == ["en_US-ryan-medium"]  # its download/load started
        assert client.get("/api/v1/voice/voices", headers=h).json()["chosen"] == "en_US-ryan-medium"

        assert client.put("/api/v1/voice/voices", json={"voice": "../etc/passwd"}, headers=h).status_code == 422
        assert client.put("/api/v1/voice/voices", json={"voice": "en_US-nobody-medium"}, headers=h).status_code == 422
        r = client.put("/api/v1/voice/voices", json={"voice": ""}, headers=h)
        assert r.json()["chosen"] is None and client.get("/api/v1/voice/voices", headers=h).json()["chosen"] is None
        assert client.get("/api/v1/voice/voices").status_code in (401, 403)


def test_each_user_has_their_own_voice(tmp_path_factory):
    app, _ctx, _tts = _app(tmp_path_factory)
    with TestClient(app) as client:
        alice, bob = signup(client, "voice-al@example.com"), signup(client, "voice-bo@example.com")
        client.put("/api/v1/voice/voices", json={"voice": "en_US-ryan-medium"}, headers=alice)
        assert client.get("/api/v1/voice/voices", headers=bob).json()["chosen"] is None


def test_an_admin_can_switch_the_choice_off(tmp_path_factory):
    app, _ctx, _tts = _app(tmp_path_factory, can_choose=False)
    with TestClient(app) as client:
        h = signup(client, "voice-off@example.com")
        v = client.get("/api/v1/voice/voices", headers=h).json()
        assert v["can_choose"] is False and v["voices"] == []
        assert client.put("/api/v1/voice/voices", json={"voice": "en_US-ryan-medium"}, headers=h).status_code == 422


def test_a_sample_is_a_wav_of_the_chosen_voice_or_202_while_it_prepares(tmp_path_factory):
    app, _ctx, tts = _app(tmp_path_factory)
    uv._last_sample.clear()
    with TestClient(app) as client:
        h = signup(client, "voice-s@example.com")
        r = client.post("/api/v1/voice/voices/sample", json={"voice": "en_US-lessac-medium"}, headers=h)
        assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
        assert tts.spoken == ["en_US-lessac-medium"]
        assert (
            client.post("/api/v1/voice/voices/sample", json={"voice": "en_US-lessac-medium"}, headers=h).status_code
            == 429
        )
        uv._last_sample.clear()
        r = client.post("/api/v1/voice/voices/sample", json={"voice": "en_US-ryan-medium"}, headers=h)
        assert r.status_code == 202 and r.json() == {"status": "preparing"}  # not downloaded yet
        uv._last_sample.clear()
        assert client.post("/api/v1/voice/voices/sample", json={"voice": "nope"}, headers=h).status_code == 422


def test_no_samples_for_a_paid_engine(tmp_path_factory):
    app, _ctx, tts = _app(tmp_path_factory)
    tts.name = "openai"
    uv._last_sample.clear()
    with TestClient(app) as client:
        h = signup(client, "voice-paid@example.com")
        v = client.get("/api/v1/voice/voices", headers=h).json()
        assert v["engine"] == "openai" and v["preview"] is False and v["can_choose"]
        assert client.post("/api/v1/voice/voices/sample", json={"voice": "alloy"}, headers=h).status_code == 403


@pytest.mark.asyncio
async def test_a_new_session_starts_with_the_saved_voice_and_ignores_one_no_longer_on_offer(tmp_path_factory):
    app, ctx, _tts = _app(tmp_path_factory)
    with TestClient(app) as client:
        h = signup(client, "voice-sess@example.com")
        uid = _uid(h)
        svc = ctx.voice
        assert await voice_routes._voice_for_session(ctx, svc, uid) is None
        client.put("/api/v1/voice/voices", json={"voice": "en_US-ryan-medium"}, headers=h)
        assert await voice_routes._voice_for_session(ctx, svc, uid) == "en_US-ryan-medium"
        svc.config.text_to_speech.user_can_choose_voice = False  # the admin switched choice off later
        assert await voice_routes._voice_for_session(ctx, svc, uid) is None
