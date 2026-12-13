import httpx

from pai.config.models.voice import VoiceConfig
from pai.voice.health import local_models, probe_whisper, voice_health


class _Svc:
    available, unavailable_reason, active_sessions = True, "", 1
    stt = type("S", (), {"supports_partials": False})()


async def test_whisper_probe_reports_up_and_down():
    cfg = VoiceConfig(speech_to_text={"provider": "whisper_server"})
    seen = {}

    def ok(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, text="OK")

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok)) as c:
        up = await probe_whisper(cfg, c)
    assert seen["url"] == "http://pai-whisper:8000/health"  # /v1 stripped
    assert up["reachable"] is True and up["latency_ms"] is not None

    def boom(request):
        raise httpx.ConnectError("no route")

    async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as c:
        down = await probe_whisper(cfg, c)
    assert down["reachable"] is False and "ConnectError" in down["error"]


async def test_voice_health_combines_service_and_whisper_state():
    cfg = VoiceConfig(speech_to_text={"provider": "whisper_server"}, text_to_speech={"provider": "fake"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as c:
        out = await voice_health(_Svc(), cfg, c)
    assert out["available"] is True and out["whisper_server"]["reachable"] is False and out["ok"] is False
    assert out["active_sessions"] == 1 and "api_key" not in str(out)


def test_local_models_report_missing_and_present_files(tmp_path):
    cfg = VoiceConfig(
        speech_to_text={"provider": "vosk", "vosk": {"model": "vosk-model-x"}},
        text_to_speech={"provider": "piper", "piper": {"voice": "v1"}},
        local_models={"directory": str(tmp_path)},
    )
    assert [m["downloaded"] for m in local_models(cfg)] == [False, False]
    (tmp_path / "vosk-model-x" / "am").mkdir(parents=True)
    (tmp_path / "vosk-model-x" / "am" / "final.mdl").write_bytes(b"x" * 10)
    (tmp_path / "v1.onnx").write_bytes(b"y")
    (tmp_path / "v1.onnx.json").write_text("{}")
    got = local_models(cfg)
    assert [m["downloaded"] for m in got] == [True, True] and got[0]["size_bytes"] == 10
