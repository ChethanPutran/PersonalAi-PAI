from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.dependencies import get_current_user
from pai.api.routes import voice as voice_routes
from pai.config.models.voice import VoiceConfig, WakeWordConfig
from pai.voice import wake_words as ww
from pai.voice.service import VoiceService


def cfg(tmp_path, **kw):
    return WakeWordConfig(custom_dir=str(tmp_path / "models"), requests_file=str(tmp_path / "req.json"), **kw)


def test_catalog_lists_builtin_and_custom_models_but_not_junk(tmp_path):
    c = cfg(tmp_path)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "hey_nova.onnx").write_bytes(b"x")
    (tmp_path / "models" / "hey_nova.tflite").write_bytes(b"y")
    (tmp_path / "models" / "alexa.onnx").write_bytes(b"x")              # a builtin id is never shadowed
    (tmp_path / "models" / "Bad Name.onnx").write_bytes(b"x")
    (tmp_path / "models" / "notes.txt").write_text("x")
    words = {w.id: w for w in ww.all_words(c)}
    assert {"alexa", "hey_jarvis"} <= set(words)
    assert words["hey_nova"].kind == "custom" and words["hey_nova"].formats == ["onnx", "tflite"]
    assert words["alexa"].kind == "builtin" and "Bad Name" not in words and len(words) == len(ww.BUILTIN) + 1


def test_model_path_only_serves_matching_custom_files(tmp_path):
    c = cfg(tmp_path)
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "hey_nova.onnx").write_bytes(b"x")
    (tmp_path / "secret.onnx").write_bytes(b"s")
    assert ww.model_path(c, "hey_nova", "onnx").name == "hey_nova.onnx"
    for bad in ("../secret", "..", "hey_nova/../../secret", "", "HEY"):
        assert ww.model_path(c, bad, "onnx") is None
    assert ww.model_path(c, "hey_nova", "exe") is None and ww.model_path(c, "nope", "onnx") is None


async def test_requests_are_validated_limited_and_resolved(tmp_path):
    s = ww.WakeRequestStore(cfg(tmp_path, max_open_requests_per_user=2))
    r = await s.submit("u1", "  Hey   Nova ")
    assert r.phrase == "Hey Nova" and r.status == "open"
    with pytest.raises(ww.WakeRequestError):
        await s.submit("u1", "hey nova")                                   # same phrase
    for bad in ("", "ab", "x" * 41, "rm -rf /;", "<script>"):
        with pytest.raises(ww.WakeRequestError):
            await s.submit("u1", bad)
    await s.submit("u1", "Computer please")
    with pytest.raises(ww.WakeRequestError):
        await s.submit("u1", "third one")                                  # limit of 2 open
    assert len(await s.for_user("u1")) == 2 and await s.for_user("u2") == []
    done = await s.resolve(r.id, "done", "added", "hey_nova")
    assert done.status == "done" and done.word_id == "hey_nova"
    await s.submit("u1", "third one")                                      # a handled request frees a slot
    with pytest.raises(ww.WakeRequestError):
        await s.resolve("missing", "done")


def make_app(tmp_path, **kw):
    voice_cfg = VoiceConfig(wake_word=cfg(tmp_path, **kw))
    svc = VoiceService(voice_cfg, stt=None, tts=None, runner=None)
    app = FastAPI()
    app.include_router(voice_routes.router)
    app.state.context = SimpleNamespace(voice=svc)
    app.dependency_overrides[get_current_user] = lambda: "user-1"
    return app


def test_routes_list_request_and_serve_models(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "hey_nova.onnx").write_bytes(b"MODEL")
    c = TestClient(make_app(tmp_path))
    body = c.get("/voice/wake-words").json()
    assert body["engine"] == "openwakeword" and "hey_nova" in [w["id"] for w in body["words"]]
    assert c.get("/voice/wake-words/hey_nova/model?format=onnx").content == b"MODEL"
    assert c.get("/voice/wake-words/alexa/model").status_code == 404          # builtin: from the library, not us
    assert c.get("/voice/wake-words/..%2Fsecret/model").status_code == 404
    r = c.post("/voice/wake-words/requests", json={"phrase": "Hey Atlas"})
    assert r.status_code == 201 and "user_id" not in r.json()
    assert c.post("/voice/wake-words/requests", json={"phrase": "<b>"}).status_code == 422
    assert [x["phrase"] for x in c.get("/voice/wake-words").json()["requests"]] == ["Hey Atlas"]


def test_wake_words_can_be_switched_off(tmp_path):
    c = TestClient(make_app(tmp_path, enabled=False))
    assert c.get("/voice/wake-words").json()["words"] == []
    assert c.post("/voice/wake-words/requests", json={"phrase": "Hey Atlas"}).status_code == 404


def test_admin_lists_and_resolves_requests_and_the_user_sees_the_outcome(tmp_path):
    from pai.api.dependencies import get_current_admin
    from pai.api.routes import admin as admin_routes

    app = make_app(tmp_path)
    app.include_router(admin_routes.router)
    app.dependency_overrides[get_current_admin] = lambda: "admin-1"
    c = TestClient(app)
    c.post("/voice/wake-words/requests", json={"phrase": "Hey Atlas"})
    listed = c.get("/admin/voice/wake-requests").json()["requests"]
    assert [r["phrase"] for r in listed] == ["Hey Atlas"] and listed[0]["status"] == "open"
    rid = listed[0]["id"]
    assert c.post(f"/admin/voice/wake-requests/{rid}/resolve",
                  json={"status": "done", "note": "ready", "word_id": "hey_atlas"}).json()["status"] == "done"
    mine = c.get("/voice/wake-words").json()["requests"]
    assert mine[0]["status"] == "done" and mine[0]["note"] == "ready" and mine[0]["word_id"] == "hey_atlas"
    assert c.post("/admin/voice/wake-requests/nope/resolve", json={"status": "rejected"}).status_code == 404
