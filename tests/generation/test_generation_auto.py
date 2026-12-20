"""Generation in ``provider: auto`` (PAI-BIP-010 phase D): failover per kind, what never fails over, readiness views.

Every provider talks to an ``httpx.MockTransport``; nothing reaches a real service.
"""

import base64

import httpx
import pytest
from pydantic import ValidationError

from pai.common.provider import ProviderFailure, ProviderMode, ReadinessState
from pai.config.models.generation import GenerationConfig, ImageGenConfig
from pai.generation.service import GenerationError, GenerationService

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"x" * 20
BOTH = type("S", (), {"generation_api_key": "sk-openai", "generation_gemini_api_key": "gem-secret"})()


class Tracker:
    def __init__(self):
        self.rec = []

    def record_metered(self, **kw):
        self.rec.append(kw)


def auto(order, secrets=BOTH, **kinds):
    cfg = {k: {"provider": "auto", "auto_order": order} for k in ("image", "audio", "video")}
    for k, v in kinds.items():
        cfg[k] = {**cfg[k], **v}
    return GenerationConfig(**cfg)


def service(handler, cfg, secrets=BOTH, **kw):
    return GenerationService(cfg, secrets, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kw)


def host(req):
    return "gemini" if req.url.host == "generativelanguage.googleapis.com" else "openai"


def gemini_png():
    return httpx.Response(200, json={"predictions": [{"bytesBase64Encoded": base64.b64encode(PNG).decode()}]})


def openai_png():
    return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})


# ---- settings ---------------------------------------------------------------------------------------------------------


def test_auto_needs_an_explicit_order_because_every_provider_is_paid():
    with pytest.raises(ValidationError, match="needs auto_order"):
        ImageGenConfig(provider="auto")
    with pytest.raises(ValidationError, match="more than once"):
        ImageGenConfig(provider="auto", auto_order=["openai", "openai"])
    with pytest.raises(ValidationError):
        ImageGenConfig(provider="auto", auto_order=["auto"])
    assert ImageGenConfig(provider="auto", auto_order=["gemini"]).effective_order() == ["gemini"]
    # a named provider ignores auto_order
    assert ImageGenConfig(provider="openai", auto_order=["gemini"]).effective_order() == ["openai"]


# ---- failover ---------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rate_limited_first_provider_fails_over_and_each_key_goes_only_to_its_own_host():
    seen = []

    def h(req):
        seen.append((host(req), req.headers.get("authorization"), req.headers.get("x-goog-api-key")))
        return httpx.Response(429) if host(req) == "openai" else gemini_png()

    tr = Tracker()
    m = await service(h, auto(["openai", "gemini"]), cost_tracker=tr).image("u1", "a fox")
    assert m.detail["provider"] == "gemini" and m.model == "imagen-4.0-generate-001"
    assert m.detail["providers_tried"] == [
        {"provider": "openai", "failure": "rate_limited", "message": m.detail["providers_tried"][0]["message"]}
    ]
    assert seen == [("openai", "Bearer sk-openai", None), ("gemini", None, "gem-secret")]
    assert len(tr.rec) == 1 and tr.rec[0]["model"] == "imagen-4.0-generate-001"  # only the answer is charged
    assert "sk-openai" not in str(m.detail) and "gem-secret" not in str(m.detail)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"error": {"message": "content policy"}}),  # declined: never shopped around
        httpx.Response(404),
    ],
)
async def test_a_declined_request_does_not_fail_over(response):
    calls = []

    def h(req):
        calls.append(host(req))
        return response

    with pytest.raises(GenerationError) as err:
        await service(h, auto(["openai", "gemini"])).image("u1", "a fox")
    assert calls == ["openai"] and err.value.failure is ProviderFailure.BAD_REQUEST


@pytest.mark.asyncio
async def test_gemini_declining_the_content_does_not_fail_over_to_openai():
    calls = []

    def h(req):
        calls.append(host(req))
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "no"}]}}]})

    cfg = auto(["gemini", "openai"], image={"model": "gemini-2.5-flash-image"})
    with pytest.raises(GenerationError, match="declined") as err:
        await service(h, cfg).image("u1", "a fox")
    assert calls == ["gemini"] and err.value.failure is None


@pytest.mark.asyncio
async def test_unreadable_reply_and_server_error_fail_over_and_all_failing_lists_every_try():
    def h(req):
        if host(req) == "openai":
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"not an image").decode()}]})
        return httpx.Response(503)

    with pytest.raises(GenerationError) as err:
        await service(h, auto(["openai", "gemini"])).image("u1", "a fox")
    assert "openai" in str(err.value) and "gemini" in str(err.value)
    assert err.value.failure is ProviderFailure.SERVER_ERROR


@pytest.mark.asyncio
async def test_provider_without_key_is_skipped_not_tried():
    only_openai = type("S", (), {"generation_api_key": "sk-openai", "generation_gemini_api_key": None})()
    calls = []

    def h(req):
        calls.append(host(req))
        return openai_png()

    m = await service(h, auto(["gemini", "openai"]), only_openai).image("u1", "a fox")
    assert calls == ["openai"] and m.detail["provider"] == "openai" and "providers_tried" not in m.detail


@pytest.mark.asyncio
async def test_configured_model_and_voice_apply_to_the_first_provider_only():
    bodies = []

    def h(req):
        bodies.append((host(req), req.content))
        if host(req) == "openai":
            return httpx.Response(500)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;rate=24000", "data": "AAAA"}}]}}
                ]
            },
        )

    cfg = auto(["openai", "gemini"], audio={"model": "gpt-4o-mini-tts", "voice": "nova"})
    m = await service(h, cfg).audio("u1", "hello", voice="alloy")
    assert (
        m.detail["provider"] == "gemini" and m.detail["voice"] == "Kore" and m.model == "gemini-2.5-flash-preview-tts"
    )
    assert b'"voice":"alloy"' in bodies[0][1].replace(b" ", b"")  # the first provider got the asked voice


@pytest.mark.asyncio
async def test_video_fails_over_before_the_job_starts_but_never_after():
    calls = []

    def not_started(req):
        calls.append((host(req), req.method, req.url.path))
        if host(req) == "openai":
            return httpx.Response(503)
        if req.url.path.endswith(":predictLongRunning"):
            return httpx.Response(200, json={"name": "models/veo/operations/op1"})
        if "operations/op1" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "done": True,
                    "response": {
                        "generateVideoResponse": {
                            "generatedSamples": [
                                {"video": {"uri": "https://generativelanguage.googleapis.com/v1beta/files/v:download"}}
                            ]
                        }
                    },
                },
            )
        return httpx.Response(200, content=MP4)

    m = await service(not_started, auto(["openai", "gemini"])).video("u1", "a fox", poll_every=0)
    assert m.detail["provider"] == "gemini" and m.detail["providers_tried"][0]["failure"] == "server_error"

    started = []

    def fails_after_start(req):
        started.append(host(req))
        if req.method == "POST":
            return httpx.Response(200, json={"id": "video_1", "status": "queued"})
        return httpx.Response(503)  # the poll fails: the job may be billed already

    with pytest.raises(GenerationError) as err:
        await service(fails_after_start, auto(["openai", "gemini"])).video("u1", "a fox", poll_every=0)
    assert set(started) == {"openai"} and err.value.failure is None


@pytest.mark.asyncio
async def test_rate_limit_opens_the_circuit_so_the_next_request_skips_that_provider():
    calls = []

    def h(req):
        calls.append(host(req))
        return httpx.Response(429) if host(req) == "openai" else gemini_png()

    s = service(h, auto(["openai", "gemini"]))
    await s.image("u1", "a fox")
    calls.clear()
    m = await s.image("u1", "a cat")
    assert calls == ["gemini"] and "providers_tried" not in m.detail
    views = {v.family: v for v in s.family_views()}
    openai = next(r for r in views["generation.image"].providers if r.provider == "openai")
    assert openai.state is ReadinessState.COOLING_DOWN and openai.last_failure_kind is ProviderFailure.RATE_LIMITED
    # a reload builds new chains: every circuit closed again
    s.reconfigure(auto(["openai", "gemini"]))
    openai = next(r for r in s.family_views()[0].providers if r.provider == "openai")
    assert openai.state is ReadinessState.READY


@pytest.mark.asyncio
async def test_a_switched_off_kind_is_refused_before_any_call():
    calls = []
    s = service(lambda r: calls.append(r) or openai_png(), auto(["openai"], image={"enabled": False}))
    with pytest.raises(GenerationError, match="switched off") as err:
        await s.image("u1", "a fox")
    assert calls == [] and err.value.failure is None


# ---- named mode and the admin view ------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_named_mode_is_unchanged_and_errors_carry_a_failure_kind():
    def h(req):
        raise httpx.ConnectError("down")

    s = service(h, GenerationConfig())
    assert s.chains == {}
    with pytest.raises(GenerationError) as err:
        await s.image("u1", "a fox")
    assert err.value.failure is ProviderFailure.UNREACHABLE
    m = await service(lambda r: openai_png(), GenerationConfig()).image("u1", "a fox")
    assert m.detail["provider"] == "openai" and "providers_tried" not in m.detail
    nokey = service(lambda r: openai_png(), GenerationConfig(), type("S", (), {"generation_api_key": None})())
    with pytest.raises(GenerationError) as err:
        await nokey.image("u1", "a fox")
    assert err.value.failure is ProviderFailure.NOT_CONFIGURED


def test_family_views_and_health_show_readiness_without_any_key():
    nogem = type("S", (), {"generation_api_key": "sk-openai", "generation_gemini_api_key": None})()
    s = service(lambda r: openai_png(), auto(["gemini", "openai"], video={"provider": "openai"}), nogem)
    views = {v.family: v for v in s.family_views()}
    assert set(views) == {"generation.image", "generation.audio", "generation.video"}
    image = views["generation.image"]
    assert image.mode is ProviderMode.AUTO and image.order == ["gemini", "openai"] and not image.probe_allowed
    gem = next(r for r in image.providers if r.provider == "gemini")
    assert gem.state is ReadinessState.MISSING_KEY and gem.env_var == "GENERATION__GEMINI_API_KEY"
    assert views["generation.video"].mode is ProviderMode.NAMED and views["generation.video"].active == "openai"
    dumped = str([v.model_dump() for v in s.family_views()]) + str([h.as_dict() for h in s.health()])
    assert "sk-openai" not in dumped
    rows = {h.kind: h for h in s.health()}
    assert rows["image generation"].provider == "auto" and rows["image generation"].configured
    assert "1 ready" in rows["image generation"].detail
    assert "image=auto: gemini, openai" in s.reconfigure(auto(["gemini", "openai"]))
