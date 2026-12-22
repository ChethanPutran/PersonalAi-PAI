"""Token budget (PAI-LLM-009): prompt + output must fit the model's context window."""

from __future__ import annotations

import pytest

from pai.config.models.llm import LLMContextConfig, LLMProviderConfig
from pai.llm.context_window import CONTEXT_FULL, OUTPUT_CAP, ContextGuard, PromptTooLarge, estimate_request_tokens
from pai.llm.models import LLMMessage, LLMRequest, LLMResponse, LLMUsage
from pai.llm.router import LLMRouter

MODEL = "m/local"


def _msgs(tokens: int):
    return [LLMMessage(role="user", content="x" * (tokens * 4))]


def _guard(window=16384, **cfg) -> ContextGuard:
    g = ContextGuard()
    g.configure(LLMContextConfig(**cfg), {MODEL: window})
    return g


def test_window_resolution_override_beats_registry_and_unknown_is_none():
    g = ContextGuard()
    g.configure(LLMContextConfig(windows={MODEL: 8000}), {MODEL: 33000, "other": 4096})
    assert g.window_for(MODEL) == 8000
    assert g.window_for("other") == 4096
    assert g.window_for("nobody") is None


def test_unknown_window_never_checks():
    g = ContextGuard()
    g.configure(LLMContextConfig(), {})
    budget, attrs = g.check("planner", MODEL, _msgs(500_000), 6000)
    assert budget is None and attrs == {}


def test_fitting_prompt_is_untouched_and_large_output_is_clamped():
    g = _guard()
    _, ok = g.check("planner", MODEL, _msgs(8592), 4000)
    assert ok["ctx_result"] == "ok" and "clamp_to" not in ok
    _, clamped = g.check("planner", MODEL, _msgs(8592), 12000)
    assert clamped["ctx_result"] == "clamped" and clamped["ctx_clamped_from"] == 12000
    assert 0 < clamped["clamp_to"] < 12000
    assert clamped["clamp_to"] + clamped["ctx_prompt_est"] <= 16384


def test_the_observed_failure_is_refused_with_how_much_must_go():
    """Trace 5804adb9: a 16,299-token prompt on a 16,384-token window."""
    g = _guard()
    with pytest.raises(PromptTooLarge) as e:
        g.check("planner", MODEL, _msgs(16299), 6000)
    assert e.value.window == 16384 and e.value.over_by > 0
    assert "context window" in str(e.value) and "max_tokens" not in str(e.value)


def test_log_only_mode_records_but_does_not_raise():
    g = _guard(enforce=False)
    _, attrs = g.check("planner", MODEL, _msgs(16299), 6000)
    assert attrs["ctx_result"] == "too_large" and attrs["ctx_enforced"] is False


def test_images_count():
    with_image = [LLMMessage(role="user", content="hi")]
    base = estimate_request_tokens(with_image)
    from pai.llm.models import ImagePart

    with_image[0].images.append(ImagePart(media_type="image/png", data=b"\x89PNG" + b"0" * 10))
    assert estimate_request_tokens(with_image) >= base + 1000


def test_estimate_calibrates_from_reported_usage():
    g = _guard()
    before = g.budget(MODEL, _msgs(1000), None).prompt_tokens
    for _ in range(10):
        g.record_usage(MODEL, 1000, 1400)  # the provider counts 40% more than we estimate
    after = g.budget(MODEL, _msgs(1000), None).prompt_tokens
    assert after > before * 1.3
    for _ in range(40):
        g.record_usage(MODEL, 1000, 10_000)  # absurd ratios are bounded
    assert g.budget(MODEL, _msgs(1000), None).prompt_tokens <= int(estimate_request_tokens(_msgs(1000)) * 1.5) + 1


def test_length_stop_is_classified_by_cause():
    assert ContextGuard.classify_length(16384, 16299, 85) == CONTEXT_FULL
    assert ContextGuard.classify_length(16384, 8592, 6000) == OUTPUT_CAP
    assert ContextGuard.classify_length(None, 100, 100) == OUTPUT_CAP


# ── through the router, with a fake provider ───────────────────────────────


class _Fake:
    def __init__(self, completion=50, finish="stop", prompt=None):
        self.requests, self.completion, self.finish, self.prompt = [], completion, finish, prompt

    async def generate(self, request):
        self.requests.append(request)
        used = self.prompt if self.prompt is not None else estimate_request_tokens(request.messages)
        return LLMResponse(
            content="ok",
            provider=request.provider or "local",
            model=request.model or MODEL,
            usage=LLMUsage(prompt_tokens=used, completion_tokens=self.completion),
            finish_reason=self.finish,
        )


def _router(fake, **cfg):
    r = LLMRouter(LLMProviderConfig(provider="local", model=MODEL, base_url="http://x", max_retries=0))
    r._providers[r.default_route.provider] = fake
    r.set_context(LLMContextConfig(**cfg), {MODEL: 16384})
    return r


@pytest.mark.asyncio
async def test_router_clamps_max_tokens_before_the_call():
    fake = _Fake()
    r = _router(fake)
    await r.generate_request(LLMRequest(messages=_msgs(8592), model=MODEL, max_tokens=12000), route="planner")
    sent = fake.requests[0].max_tokens
    assert sent < 12000 and sent + 8592 <= 16384


@pytest.mark.asyncio
async def test_router_refuses_without_calling_the_provider():
    fake = _Fake()
    r = _router(fake)
    with pytest.raises(PromptTooLarge):
        await r.generate_request(LLMRequest(messages=_msgs(16299), model=MODEL, max_tokens=6000), route="planner")
    assert fake.requests == []


@pytest.mark.asyncio
async def test_router_tags_a_context_full_stop():
    fake = _Fake(completion=85, finish="length", prompt=16299)
    r = _router(fake)
    resp = await r.generate_request(LLMRequest(messages=_msgs(5000), model=MODEL, max_tokens=6000), route="planner")
    assert resp.metadata["truncation"] == CONTEXT_FULL


@pytest.mark.asyncio
async def test_router_tags_an_output_cap_stop():
    fake = _Fake(completion=6000, finish="length", prompt=5000)
    r = _router(fake)
    resp = await r.generate_request(LLMRequest(messages=_msgs(5000), model=MODEL, max_tokens=6000), route="planner")
    assert resp.metadata["truncation"] == OUTPUT_CAP


@pytest.mark.asyncio
async def test_enforce_off_sends_the_request_unchanged():
    fake = _Fake()
    r = _router(fake, enforce=False)
    await r.generate_request(LLMRequest(messages=_msgs(16299), model=MODEL, max_tokens=6000), route="planner")
    assert fake.requests[0].max_tokens == 6000


def test_config_group_is_reloadable_and_strict():
    from pai.config.reload import LIVE_GROUPS

    assert "llm_context" in LIVE_GROUPS["llm"]


def test_a_prompt_that_fits_but_leaves_less_than_the_callers_room_is_refused_not_clamped():
    """ISS-0212: the planner needs room for a whole plan; 900 tokens left would cut it off."""
    g = _guard(window=16384)
    msgs = _msgs(14900)  # about 16384 - 14900 - margin = ~990 left
    _, attrs = g.check("planner", MODEL, msgs, 6000)  # no caller room: only clamped
    assert attrs["ctx_result"] == "clamped"
    with pytest.raises(PromptTooLarge) as err:
        g.check("planner", MODEL, msgs, 6000, min_output=2000)
    assert err.value.min_output == 2000 and err.value.over_by > 500
