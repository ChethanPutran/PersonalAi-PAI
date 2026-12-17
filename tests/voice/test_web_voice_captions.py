"""The web voice call shows both sides live (ISS-0387): voice-captions.js is served publicly and the chat page
draws its changes. The caption rules themselves are tested in tests/admin/js/voice_captions.test.mjs."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import home
from pai.voice.models import AssistantInterrupted, AssistantTextDelta, TranscriptFinal, TranscriptPartial

USER_DIR = Path(home.__file__).parent.parent / "user"


def test_script_is_served_and_public() -> None:
    app = FastAPI()
    app.include_router(home.router)
    r = TestClient(app).get("/voice-captions.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert "PAIVoiceCaptions" in r.text
    assert "/voice-captions.js" in _PUBLIC_PATHS  # the chat page loads it before any token exists


def test_chat_page_feeds_every_voice_frame_to_the_captions() -> None:
    html = (USER_DIR / "chat.html").read_text(encoding="utf-8")
    assert '<script src="/voice-captions.js"></script>' in html
    assert "voice.captions.apply(d)" in html and "function voiceCaption(" in html


def test_the_frames_the_captions_read_carry_the_fields_they_use() -> None:
    """The browser and the app key lines by these fields: a rename here must break a test, not the captions."""
    assert set(TranscriptPartial(turn_id="t", text="a").model_dump()) >= {"type", "turn_id", "text"}
    assert set(TranscriptFinal(turn_id="t", text="a").model_dump()) >= {"type", "turn_id", "text"}
    assert set(AssistantTextDelta(turn_id="t", response_id="r", delta="a").model_dump()) >= {"response_id", "delta"}
    assert set(AssistantInterrupted(reason="barge_in").model_dump()) >= {"response_id", "spoken_text"}
