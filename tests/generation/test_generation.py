import base64
import io as _io
import wave as _wave

import httpx
import pytest

from pai.config.models.generation import GenerationConfig, GenProvider
from pai.generation.service import GenerationError, GenerationService, build_gemini_key, build_key

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"x" * 20


class Tracker:
    def __init__(self):
        self.rec = []

    def record_metered(self, **kw):
        self.rec.append(kw)


class Guard:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, 0

    async def check(self, user_id):
        self.calls += 1
        if self.fail:
            raise RuntimeError("monthly limit reached")


def svc(handler, cfg=None, **kw):
    s = GenerationService(
        cfg or GenerationConfig(),
        type("S", (), {"generation_api_key": "sk-secret"})(),
        **kw,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return s


@pytest.mark.asyncio
async def test_image_base64_and_url_results_and_costs():
    seen = []

    def h(req):
        seen.append((str(req.url), req.headers["authorization"], req.content))
        if req.url.path.endswith("/images/generations"):
            return httpx.Response(
                200, json={"data": [{"b64_json": base64.b64encode(PNG).decode(), "revised_prompt": "r"}]}
            )
        return httpx.Response(200, content=PNG)

    tr, g = Tracker(), Guard()
    cfg = GenerationConfig(image={"cost_per_image_usd": 0.04})
    m = await svc(h, cfg, cost_tracker=tr, usage_guard=g).image("u1", "a fox", "512x512")
    assert (m.ext, m.mime) == ("png", "image/png") and m.detail["size"] == "512x512"
    assert b'"model":"gpt-image-1"' in seen[0][2].replace(b" ", b"") and b"response_format" not in seen[0][2]
    assert tr.rec[0]["cost_usd"] == 0.04 and tr.rec[0]["unit"] == "images" and g.calls == 1
    dall = GenerationConfig(image={"model": "dall-e-3"})

    def h2(req):
        if "images/generations" in str(req.url):
            return httpx.Response(200, json={"data": [{"url": "https://cdn.example/x.png"}]})
        return httpx.Response(200, content=PNG)

    assert (await svc(h2, dall).image("u1", "x")).ext == "png"

    def h3(req):
        return httpx.Response(200, json={"data": [{"url": "http://insecure/x.png"}]})

    with pytest.raises(GenerationError, match="could not be read"):
        await svc(h3, dall).image("u1", "x")


@pytest.mark.asyncio
async def test_bad_replies_limits_and_errors_are_plain_and_never_leak_the_key():
    def notimg(r):
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"<html>").decode()}]})

    with pytest.raises(GenerationError, match="PNG, JPEG or WebP"):
        await svc(notimg).image("u1", "x")
    for code, msg in ((401, "refused the API key"), (429, "rate limited"), (500, "HTTP 500")):
        with pytest.raises(GenerationError, match=msg) as e:
            await svc(lambda r, c=code: httpx.Response(c)).image("u1", "x")
        assert "sk-secret" not in str(e.value)

    def pol(r):
        return httpx.Response(400, json={"error": {"message": "Your request was rejected by the safety system"}})

    with pytest.raises(GenerationError, match="declined this request: Your request was rejected"):
        await svc(pol).image("u1", "x")
    with pytest.raises(GenerationError, match="description"):
        await svc(notimg).image("u1", "  ")
    for bad in ("big", "10x10", "99999x1", "1024x1024; rm"):
        with pytest.raises(GenerationError, match="size must"):
            await svc(notimg).image("u1", "x", bad)
    with pytest.raises(GenerationError, match="switched off"):
        await svc(notimg, GenerationConfig(image={"enabled": False})).image("u1", "x")
    with pytest.raises(GenerationError, match="monthly limit"):
        await svc(notimg, usage_guard=Guard(fail=True)).image("u1", "x")
    nokey = GenerationService(GenerationConfig(), None, client=httpx.AsyncClient(transport=httpx.MockTransport(notimg)))
    with pytest.raises(GenerationError, match="no API key"):
        await nokey.image("u1", "x")
    huge = GenerationConfig(max_output_mb=1)

    def big(r):
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG + b"0" * 2_000_000).decode()}]})

    with pytest.raises(GenerationError, match="larger than 1 MB"):
        await svc(big, huge).image("u1", "x")


def test_the_llm_key_is_only_reused_for_the_default_openai_endpoint():
    secrets = type("S", (), {"generation_api_key": None})()
    assert build_key(GenerationConfig(), secrets, {"openai": "llm-key"}) == "llm-key"
    assert build_key(GenerationConfig(), secrets, {"gemini": "llm-key"}) is None  # only an openai provider's key
    assert build_key(GenerationConfig(base_url="https://other.example/v1"), secrets, {"openai": "llm-key"}) is None
    own = type("S", (), {"generation_api_key": "gen"})()
    assert build_key(GenerationConfig(base_url="https://other.example/v1"), own, {"openai": "llm-key"}) == "gen"


@pytest.mark.asyncio
async def test_audio_speech():
    got = {}

    def h(req):
        got["body"] = req.content
        return httpx.Response(200, content=b"ID3" + b"x" * 10, headers={"content-type": "audio/mpeg"})

    tr = Tracker()
    m = await svc(h, GenerationConfig(audio={"cost_per_1k_chars_usd": 0.015}), cost_tracker=tr).audio(
        "u1", "Hello world", "Nova", "calm"
    )
    assert (
        (m.ext, m.mime) == ("mp3", "audio/mpeg")
        and b'"voice":"nova"' in got["body"].replace(b" ", b"")
        and b"instructions" in got["body"]
    )
    assert (
        tr.rec[0]["units"] == 11 and tr.rec[0]["unit"] == "chars" and tr.rec[0]["cost_usd"] == pytest.approx(0.000165)
    )
    with pytest.raises(GenerationError, match="at most 10"):
        await svc(h, GenerationConfig(audio={"max_chars": 10})).audio("u1", "x" * 11)
    with pytest.raises(GenerationError, match="voice must"):
        await svc(h).audio("u1", "hi", "al ice;")
    with pytest.raises(GenerationError, match="did not return audio"):
        await svc(lambda r: httpx.Response(200, json={}, headers={"content-type": "application/json"})).audio(
            "u1", "hi"
        )
    w = await svc(h, GenerationConfig(audio={"format": "opus"})).audio("u1", "hi")
    assert w.ext == "ogg" and w.mime == "audio/ogg"


@pytest.mark.asyncio
async def test_video_job_is_polled_until_done_and_failures_and_timeouts_are_reported():
    states = iter(["queued", "in_progress", "completed"])

    def h(req):
        p = req.url.path
        if req.method == "POST":
            return httpx.Response(200, json={"id": "video_123", "status": "queued"})
        if p.endswith("/content"):
            return httpx.Response(200, content=MP4)
        return httpx.Response(200, json={"id": "video_123", "status": next(states)})

    tr = Tracker()
    m = await svc(h, GenerationConfig(video={"cost_per_second_usd": 0.1}), cost_tracker=tr).video(
        "u1", "waves", 99, poll_every=0
    )
    assert (m.ext, m.mime) == ("mp4", "video/mp4") and m.detail["seconds"] == 12  # capped by max_seconds
    assert tr.rec[0]["units"] == 12 and tr.rec[0]["cost_usd"] == pytest.approx(1.2)

    def fail(r):
        return (
            httpx.Response(200, json={"id": "v1", "status": "failed", "error": {"message": "moderation"}})
            if r.method == "GET"
            else httpx.Response(200, json={"id": "v1", "status": "queued"})
        )

    with pytest.raises(GenerationError, match="could not be made: moderation"):
        await svc(fail).video("u1", "x", poll_every=0)

    def slow(r):
        return httpx.Response(200, json={"id": "v1", "status": "in_progress"})

    with pytest.raises(GenerationError, match="not ready after"):
        await svc(slow, GenerationConfig(video={"poll_timeout_seconds": 0.05})).video("u1", "x", poll_every=0.01)
    with pytest.raises(GenerationError, match="did not start"):
        await svc(lambda r: httpx.Response(200, json={"id": "../etc"})).video("u1", "x", poll_every=0)

    def notvid(r):
        return (
            httpx.Response(200, json={"id": "v1", "status": "completed"})
            if "content" not in str(r.url)
            else httpx.Response(200, content=b"not a video")
        )

    with pytest.raises(GenerationError, match="MP4 or WebM"):
        await svc(notvid).video("u1", "x", poll_every=0)


def test_reconfigure_applies_new_settings():
    s = svc(lambda r: httpx.Response(200))
    assert "image=openai" in s.reconfigure(GenerationConfig(base_url="https://other.example/v1"))
    assert s.cfg.base_url == "https://other.example/v1"


# ---- Gemini ----------------------------------------------------------------------------------------------------------


GEM = type("S", (), {"generation_gemini_api_key": "gem-secret", "generation_api_key": None, "llm_api_key": "llm"})()


def gsvc(handler, **cfg):
    kinds = {k: {"provider": "gemini"} for k in ("image", "audio", "video")}
    for k, v in cfg.items():
        kinds[k] = {**kinds[k], **v}
    return GenerationService(
        GenerationConfig(**kinds), GEM, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


@pytest.mark.asyncio
async def test_gemini_image_imagen_and_native_models_use_the_key_header_and_an_aspect_ratio():
    seen = []

    def h(req):
        seen.append((req.url.path, req.headers.get("x-goog-api-key"), req.headers.get("authorization"), req.content))
        if ":predict" in req.url.path:
            return httpx.Response(200, json={"predictions": [{"bytesBase64Encoded": base64.b64encode(PNG).decode()}]})
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "ok"},
                                {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(PNG).decode()}},
                            ]
                        }
                    }
                ]
            },
        )

    tr = Tracker()
    s = gsvc(h)
    s.cost_tracker = tr
    m = await s.image("u1", "a fox", "1920x1080")
    assert m.ext == "png" and m.model == "imagen-4.0-generate-001" and m.detail["provider"] == "gemini"
    path, key, auth, body = seen[0]
    assert (
        path.endswith("/models/imagen-4.0-generate-001:predict")
        and key == "gem-secret"
        and auth is None
        and b'"16:9"' in body.replace(b" ", b"")
    )
    n = await gsvc(h, image={"model": "gemini-2.5-flash-image"}).image("u1", "a fox", "512x768")
    assert (
        n.ext == "png" and seen[1][0].endswith(":generateContent") and b"IMAGE" in seen[1][3] and b"3:4" in seen[1][3]
    )
    with pytest.raises(GenerationError, match="no image"):
        await gsvc(lambda r: httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})).image("u1", "x")
    with pytest.raises(GenerationError, match="model must"):
        await gsvc(h, image={"model": "../x"}).image("u1", "x")


@pytest.mark.asyncio
async def test_gemini_speech_pcm_becomes_a_playable_wav():
    pcm = b"\x01\x00" * 2400
    got = {}

    def h(req):
        got["body"] = req.content
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "audio/L16;codec=pcm;rate=24000",
                                        "data": base64.b64encode(pcm).decode(),
                                    }
                                }
                            ]
                        }
                    }
                ]
            },
        )

    m = await gsvc(h).audio("u1", "Hello world", None, "cheerful")
    assert (
        (m.ext, m.mime) == ("wav", "audio/wav")
        and m.detail["voice"] == "Kore"
        and b"Kore" in got["body"]
        and b"cheerful" in got["body"]
    )
    with _wave.open(_io.BytesIO(m.data)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 24000, 2400)
    assert (await gsvc(h).audio("u1", "hi", "Puck")).detail["voice"] == "Puck"  # Gemini voice names keep their case
    with pytest.raises(GenerationError, match="no audio"):
        await gsvc(lambda r: httpx.Response(200, json={"candidates": []})).audio("u1", "hi")


@pytest.mark.asyncio
async def test_gemini_video_operation_is_polled_and_the_key_never_leaves_google():
    calls = []
    polls = iter([False, True])

    def h(req):
        calls.append((req.method, str(req.url), req.headers.get("x-goog-api-key")))
        p = req.url.path
        if req.method == "POST":
            return httpx.Response(200, json={"name": "models/veo-3.0-generate-001/operations/abc123"})
        if "/operations/" in p:
            if next(polls):
                return httpx.Response(
                    200,
                    json={
                        "done": True,
                        "response": {
                            "generateVideoResponse": {
                                "generatedSamples": [
                                    {
                                        "video": {
                                            "uri": "https://generativelanguage.googleapis.com/v1beta/files/v1:download?alt=media"
                                        }
                                    }
                                ]
                            }
                        },
                    },
                )
            return httpx.Response(200, json={"done": False})
        if "/files/" in p:
            return httpx.Response(302, headers={"location": "https://storage.example/vid.mp4"})
        return httpx.Response(200, content=MP4)

    tr = Tracker()
    s = gsvc(h, video={"cost_per_second_usd": 0.5})
    s.cost_tracker = tr
    m = await s.video("u1", "waves", 3, "720x1280", poll_every=0)
    assert (m.ext, m.mime) == ("mp4", "video/mp4") and m.detail["seconds"] == 8  # Veo 3 renders 8 s clips
    assert tr.rec[0]["units"] == 8 and tr.rec[0]["cost_usd"] == 4.0
    keyed = [c for c in calls if c[2]]
    assert (
        all("generativelanguage.googleapis.com" in c[1] for c in keyed)
        and calls[-1][2] is None
        and "storage.example" in calls[-1][1]
    )


@pytest.mark.asyncio
async def test_gemini_video_failures_and_foreign_links_are_refused():
    def start():
        return httpx.Response(200, json={"name": "models/m/operations/o1"})

    def block(req):
        if req.method == "POST":
            return start()
        return httpx.Response(
            200,
            json={
                "done": True,
                "response": {"generateVideoResponse": {"raiMediaFilteredReasons": ["Blocked for safety"]}},
            },
        )

    with pytest.raises(GenerationError, match="made no video: Blocked for safety"):
        await gsvc(block).video("u1", "x", poll_every=0)

    def err(req):
        return (
            start() if req.method == "POST" else httpx.Response(200, json={"done": True, "error": {"message": "quota"}})
        )

    with pytest.raises(GenerationError, match="could not be made: quota"):
        await gsvc(err).video("u1", "x", poll_every=0)

    def foreign(req):
        if req.method == "POST":
            return start()
        return httpx.Response(
            200,
            json={
                "done": True,
                "response": {
                    "generateVideoResponse": {"generatedSamples": [{"video": {"uri": "https://evil.example/v.mp4"}}]}
                },
            },
        )

    with pytest.raises(GenerationError, match="not on the Gemini service"):
        await gsvc(foreign).video("u1", "x", poll_every=0)
    with pytest.raises(GenerationError, match="did not start"):
        await gsvc(lambda r: httpx.Response(200, json={"name": "../../etc"})).video("u1", "x", poll_every=0)

    def slow(r):
        return start() if r.method == "POST" else httpx.Response(200, json={"done": False})

    with pytest.raises(GenerationError, match="not ready after"):
        await gsvc(slow, video={"poll_timeout_seconds": 0.05}).video("u1", "x", poll_every=0.01)


def test_providers_are_chosen_per_kind_and_keys_are_separate():
    mixed = GenerationService(
        GenerationConfig(image={"provider": "gemini"}),
        type("S", (), {"generation_gemini_api_key": "g", "generation_api_key": "o"})(),
    )
    assert mixed._enabled("image") == ("gemini", "imagen-4.0-generate-001") and mixed._enabled("video") == (
        "openai",
        "sora-2",
    )
    onlyopenai = GenerationService(
        GenerationConfig(image={"provider": "gemini"}), type("S", (), {"generation_api_key": "o"})()
    )
    with pytest.raises(GenerationError, match="GENERATION__GEMINI_API_KEY"):
        onlyopenai._enabled("image")
    s = type("S", (), {"generation_gemini_api_key": None, "llm_api_key": "llm"})()
    assert (
        build_gemini_key(GenerationConfig(), s, {"gemini": "llm"}) == "llm"
        and build_gemini_key(GenerationConfig(), s, {"openai": "llm"}) is None
    )
    assert build_gemini_key(GenerationConfig(gemini_base_url="https://proxy.example/v1"), s, {"gemini": "llm"}) is None
    assert GenerationConfig().image.provider is GenProvider.OPENAI
    assert "image=gemini" in mixed.reconfigure(GenerationConfig(image={"provider": "gemini"}))


def test_generation_and_voice_share_the_provider_contract():
    from pai.config.models.generation import GenerationConfig
    from pai.generation.service import GenerationError, GenerationService
    from pai.voice.providers.errors import VoiceConfigurationError, VoiceProviderError
    from pai_providers import ProviderError, ProviderHealth

    assert issubclass(GenerationError, ProviderError) and issubclass(VoiceProviderError, ProviderError)
    assert issubclass(VoiceConfigurationError, ProviderError)
    rows = GenerationService(GenerationConfig()).health()
    assert [r.kind for r in rows] == ["image generation", "audio generation", "video generation"]
    assert all(isinstance(r, ProviderHealth) for r in rows)
    assert all(not r.configured for r in rows if (r.needs_key and "no API key" in r.detail) or "off" in r.detail)


def test_voice_health_rows_never_leak_and_say_why_unavailable():
    from pai.config.models.voice import VoiceConfig
    from pai.voice.service import VoiceService

    svc = VoiceService.build(VoiceConfig(enabled=False), runner=None)
    rows = svc.health()
    assert [r.kind for r in rows] == ["speech-to-text", "text-to-speech"]
    assert all(not r.configured and "disabled" in r.detail for r in rows)


class _LimitGuard:
    """A guard with a limit and a reserve, like UsageGuard."""

    def __init__(self, limit):
        self.limit, self.held, self.released = limit, [], []

    async def limit_for(self, user_id):
        return self.limit, "account"

    async def reserve(self, user_id, amount=None):
        self.held.append(amount)
        return amount or 0.0

    def release(self, user_id, held):
        self.released.append(held)


@pytest.mark.asyncio
async def test_priced_generation_holds_its_exact_cost_and_releases_it():
    """ISS-0172: the call holds its price while it runs."""

    def h(req):
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    g = _LimitGuard(5.0)
    cfg = GenerationConfig(image={"cost_per_image_usd": 0.04})
    await svc(h, cfg, cost_tracker=Tracker(), usage_guard=g).image("u1", "a fox")
    assert g.held == [0.04] and g.released == [0.04]


@pytest.mark.asyncio
async def test_unpriced_generation_is_refused_for_a_limited_user_only():
    """ISS-0176: an unpriced call cannot be counted, so a user with a limit may not make one."""
    calls = []

    def h(req):
        calls.append(1)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    with pytest.raises(GenerationError, match="no price configured"):
        await svc(h, usage_guard=_LimitGuard(5.0)).image("u1", "a fox")
    assert calls == []
    await svc(h, usage_guard=_LimitGuard(None)).image("u1", "a fox")  # unlimited user: fine
    assert calls


@pytest.mark.asyncio
async def test_a_result_link_to_a_private_address_is_not_downloaded():
    """ISS-0087: with a real client (none injected) the image link must resolve to public addresses only."""
    provider = GenerationService(GenerationConfig(), type("S", (), {"generation_api_key": "sk-secret"})())
    assert provider._client is None
    for url in ("https://127.0.0.1/x.png", "https://169.254.169.254/latest/meta-data", "https://[::1]/x.png"):
        with pytest.raises(GenerationError, match="private or internal"):
            await provider._download(url)


def test_the_video_capability_outlives_the_longest_video_job():
    """ISS-0087: the capability timeout covers start + render wait + download for the configured poll timeout."""
    from pai.documents.ai_tools import build_ai_tools

    def timeout_for(poll: float) -> int:
        gen = GenerationService(GenerationConfig(video={"poll_timeout_seconds": poll}), None)
        caps = build_ai_tools(object(), llm=None, guard=None, generation=gen)
        return next(c.timeout_seconds for c in caps if c.id == "document.generate_video")

    assert timeout_for(600) >= 900
    long_job = timeout_for(3600)
    assert long_job > 3600
    assert long_job >= GenerationConfig(video={"poll_timeout_seconds": 3600}).timeout_seconds + 3600
