"""A missing local voice model downloads in the background: server start-up never waits for it."""
import threading
import time
import zipfile

import pytest

from pai.config.models.voice import VoiceConfig
from pai.voice.providers import local_models
from pai.voice.providers.errors import VoiceModelPending
from pai.voice.service import VoiceService


@pytest.fixture(autouse=True)
def _clean_jobs():
    local_models._jobs.clear()
    yield
    local_models._jobs.clear()


def _fake_download(release: threading.Event, calls: list):
    def fake(url, dest):
        calls.append(url)
        release.wait(5)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w") as z:
            z.writestr("vosk-model-x/am/final.mdl", "m")
    return fake


def test_ensure_vosk_returns_at_once_and_joins_a_running_download(tmp_path, monkeypatch):
    release, calls = threading.Event(), []
    monkeypatch.setattr(local_models, "_download", _fake_download(release, calls))
    t0 = time.monotonic()
    with pytest.raises(VoiceModelPending) as first:
        local_models.ensure_vosk_model(str(tmp_path), "vosk-model-x", download=True)
    assert time.monotonic() - t0 < 1                        # did not wait for the (blocked) download
    with pytest.raises(VoiceModelPending) as second:
        local_models.ensure_vosk_model(str(tmp_path), "vosk-model-x", download=True)
    assert first.value.future is second.value.future        # one download, not two
    release.set()
    assert first.value.future.result(timeout=5) is True
    assert len(calls) == 1
    assert local_models.ensure_vosk_model(str(tmp_path), "vosk-model-x", download=True) == tmp_path / "vosk-model-x"


def test_stale_part_files_are_removed_when_no_download_is_running(tmp_path, monkeypatch):
    stale = tmp_path / "tmpabc.part"
    stale.write_bytes(b"x")
    release, calls = threading.Event(), []
    release.set()
    monkeypatch.setattr(local_models, "_download", _fake_download(release, calls))
    with pytest.raises(VoiceModelPending) as p:
        local_models.ensure_vosk_model(str(tmp_path), "vosk-model-x", download=True)
    p.value.future.result(timeout=5)
    assert not stale.exists()


def test_service_starts_unavailable_then_turns_on_when_the_model_arrives(tmp_path, monkeypatch):
    release, calls = threading.Event(), []
    monkeypatch.setattr(local_models, "_download", _fake_download(release, calls))
    monkeypatch.setattr("pai.voice.providers.factory.create_tts", lambda c, **k: object())
    monkeypatch.setattr("pai.voice.providers.vosk_stt.VoskSTT", lambda path: ("stt", path), raising=False)
    cfg = VoiceConfig(speech_to_text={"provider": "vosk", "vosk": {"model": "vosk-model-x"}}, text_to_speech={"provider": "piper"},
                      local_models={"directory": str(tmp_path), "auto_download": True})
    svc = VoiceService.build(cfg, runner=object())
    assert svc.stt is None and "downloading" in svc._reason
    release.set()
    deadline = time.monotonic() + 5
    while svc.stt is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert svc.stt == ("stt", tmp_path / "vosk-model-x")


def test_failed_download_is_reported_not_raised(tmp_path, monkeypatch):
    def boom(url, dest):
        raise RuntimeError("network down")
    monkeypatch.setattr(local_models, "_download", boom)
    cfg = VoiceConfig(speech_to_text={"provider": "vosk", "vosk": {"model": "vosk-model-x"}}, text_to_speech={"provider": "espeak"},
                      local_models={"directory": str(tmp_path), "auto_download": True})
    svc = VoiceService.build(cfg, runner=object())
    deadline = time.monotonic() + 5
    while "failed" not in svc._reason and time.monotonic() < deadline:
        time.sleep(0.05)
    assert "network down" in svc._reason and svc.stt is None
