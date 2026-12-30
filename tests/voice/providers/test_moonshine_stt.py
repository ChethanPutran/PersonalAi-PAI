"""Moonshine speech-to-text on the server: the pinned download, the stream and what the settings offer.

The library and its models are optional, so a fake library stands in; the last test uses the real ones when present.
"""

import asyncio
import hashlib
import sys
import types
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pai.config.models.moonshine_catalog import CatalogFile, MoonshineCatalog, moonshine_catalog
from pai.config.models.voice import VoiceConfig
from pai.voice.health import local_models as models_view
from pai.voice.providers import local_models
from pai.voice.providers.errors import VoiceConfigurationError, VoiceModelPending, VoiceProviderError
from pai.voice.providers.factory import create_stt
from pai.voice.providers.moonshine_stt import MoonshineSTT

REAL_MODELS = Path("data/voice_models")
FRAME = b"\x00\x01" * 640


@dataclass
class _Line:
    line_id: int
    text: str


class _FakeStream:
    """Says one more word per frame; a second line starts at the third frame."""

    def __init__(self) -> None:
        self.listener: Callable[[object], None] = lambda _event: None
        self.frames = 0
        self.closed = 0
        self.fail_at_stop = False

    def add_listener(self, listener: Callable[[object], None]) -> None:
        self.listener = listener

    def start(self) -> None: ...

    def _say(self, line_id: int, text: str) -> None:
        self.listener(types.SimpleNamespace(line=_Line(line_id, text)))

    def add_audio(self, samples: list[float], rate: int) -> None:
        assert rate == 16000 and all(-1.0 <= s <= 1.0 for s in samples)
        self.frames += 1
        self._say(*((1, " ".join(["open", "it"][: self.frames])) if self.frames < 3 else (2, "now")))

    def stop(self) -> None:
        if self.fail_at_stop:
            self.listener(types.SimpleNamespace(line=None, error=RuntimeError("boom")))
        else:
            self._say(2, "now please.")

    def close(self) -> None:
        self.closed += 1


@dataclass
class _FakeLibrary:
    streams: list[_FakeStream] = field(default_factory=list)
    closed: bool = False


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch) -> _FakeLibrary:
    lib = _FakeLibrary()

    class Transcriber:
        def __init__(self, path: Path, arch: int, update_interval: float) -> None: ...

        def create_stream(self) -> _FakeStream:
            lib.streams.append(_FakeStream())
            return lib.streams[-1]

        def close(self) -> None:
            lib.closed = True

    package = types.ModuleType("moonshine_voice")
    monkeypatch.setitem(sys.modules, "moonshine_voice", package)
    monkeypatch.setitem(sys.modules, "moonshine_voice.moonshine_api", types.SimpleNamespace(ModelArch=int))
    monkeypatch.setitem(sys.modules, "moonshine_voice.transcriber", types.SimpleNamespace(Transcriber=Transcriber))
    return lib


async def test_captions_grow_while_talking_and_the_final_text_joins_the_lines(library: _FakeLibrary) -> None:
    stt = MoonshineSTT(Path("m"), 5)
    stream = await stt.open(sample_rate=16000, language=None)
    for _ in range(3):
        await stream.push(FRAME)
    assert await stream.finish() == "open it now please."
    assert [e.text async for e in stream.partials()] == ["open", "open it", "open it now"]
    await stream.aclose()
    await stream.aclose()
    await stt.aclose()
    await asyncio.to_thread(stt._pool.shutdown, True)
    assert library.streams[0].closed == 1 and library.closed


async def test_a_failure_on_the_last_audio_is_an_error_not_an_empty_transcript(library: _FakeLibrary) -> None:
    stream = await MoonshineSTT(Path("m"), 5).open(sample_rate=16000, language=None)
    library.streams[0].fail_at_stop = True
    await stream.push(FRAME)
    with pytest.raises(VoiceProviderError, match="could not finish"):
        await stream.finish()


async def test_closing_mid_speech_ends_the_captions_and_ignores_late_audio(library: _FakeLibrary) -> None:
    stream = await MoonshineSTT(Path("m"), 5).open(sample_rate=16000, language=None)
    await stream.aclose()
    await stream.push(FRAME)
    assert await stream.finish() == "" and [e async for e in stream.partials()] == []
    assert library.streams[0].frames == 0


@pytest.fixture
def small_catalog(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """A catalogue with one two-file model, and what the download server answers for each URL."""
    content = {"stt/tiny-x/a.ort": b"weights", "stt/tiny-x/b.bin": b"words"}
    base = "https://download.moonshine.ai/"
    catalog = MoonshineCatalog(
        library_version="0",
        listening=[{"id": "tiny-x", "label": "X", "language": "en", "arch": 2, "files": sorted(content)}],
        speaking=[],
        files={
            n: CatalogFile(url=base + n, size=len(b), sha256=hashlib.sha256(b).hexdigest()) for n, b in content.items()
        },
    )
    monkeypatch.setattr(local_models, "moonshine_catalog", lambda: catalog)
    local_models._jobs.clear()
    served = {base + n: b for n, b in content.items()}

    class Reply:
        def __init__(self, body: bytes) -> None:
            self.body = body

        def __enter__(self) -> "Reply":
            return self

        def __exit__(self, *exc: object) -> None: ...

        def raise_for_status(self) -> None: ...

        def iter_bytes(self, _size: int) -> list[bytes]:
            return [self.body]

    monkeypatch.setattr(local_models.httpx, "stream", lambda _method, url, **_kw: Reply(served[url]))
    return served


def test_a_missing_model_downloads_once_and_is_then_used(tmp_path: Path, small_catalog: dict[str, bytes]) -> None:
    with pytest.raises(VoiceModelPending) as pending:
        local_models.ensure_moonshine_model(str(tmp_path), "tiny-x", download=True)
    assert pending.value.future.result(timeout=5) is True
    small_catalog.clear()  # any further download would fail
    path, arch = local_models.ensure_moonshine_model(str(tmp_path), "tiny-x", download=False)
    assert arch == 2 and (path / "a.ort").read_bytes() == b"weights"


def test_a_file_with_the_wrong_hash_is_never_kept(tmp_path: Path, small_catalog: dict[str, bytes]) -> None:
    small_catalog["https://download.moonshine.ai/stt/tiny-x/a.ort"] = b"tampered"
    with pytest.raises(VoiceModelPending) as pending:
        local_models.ensure_moonshine_model(str(tmp_path), "tiny-x", download=True)
    with pytest.raises(VoiceConfigurationError, match="checksum"):
        pending.value.future.result(timeout=5)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.parametrize("name", ["../../etc", "medium-streaming-kn"])
def test_only_models_of_the_catalogue_can_be_named(tmp_path: Path, name: str) -> None:
    with pytest.raises(VoiceConfigurationError, match="unknown Moonshine model"):
        local_models.ensure_moonshine_model(str(tmp_path), name, download=True)


def test_the_shipped_catalogue_is_complete_and_has_the_default_model() -> None:
    catalog = moonshine_catalog()
    packs = [*catalog.listening, *catalog.speaking]
    assert len({p.id for p in packs}) == len(packs)
    assert {name for p in packs for name in p.files} == set(catalog.files)
    assert not [n for n in catalog.files if ".." in n or n.startswith("/")]
    config = VoiceConfig()
    assert catalog.listening_model(config.speech_to_text.moonshine.model) is not None


def test_the_pinned_library_is_the_one_the_catalogue_was_made_for() -> None:
    assert f"moonshine-voice=={moonshine_catalog().library_version}" in Path("pyproject.toml").read_text()


def test_the_resources_page_says_whether_the_model_is_there(tmp_path: Path) -> None:
    config = VoiceConfig(
        speech_to_text={"provider": "moonshine"},
        text_to_speech={"provider": "fake"},
        local_models={"directory": str(tmp_path)},
    )
    assert [(m["engine"], m["downloaded"]) for m in models_view(config)] == [("moonshine", False)]


async def test_the_real_model_hears_a_recording() -> None:
    pytest.importorskip("moonshine_voice")
    recording = REAL_MODELS / "moonshine_test.wav"
    if not recording.exists() or not (REAL_MODELS / "moonshine").exists():
        pytest.skip("local voice models not downloaded")
    config = VoiceConfig(
        speech_to_text={"provider": "moonshine"},
        local_models={"directory": str(REAL_MODELS), "auto_download": False},
    )
    stt = create_stt(config)
    stream = await stt.open(sample_rate=16000, language=None)
    with wave.open(str(recording)) as audio:
        while pcm := audio.readframes(640):
            await stream.push(pcm)
    assert "dentist" in (await stream.finish()).lower()
    assert [e async for e in stream.partials()]
    await stt.aclose()
