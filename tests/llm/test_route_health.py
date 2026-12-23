"""Per-route outcome of model calls, read by the llm_route_failing alert (ISS-0422)."""

from types import SimpleNamespace

import pytest

from pai.llm.context_window import PromptTooLarge
from pai.llm.provider import LLMMessage, LLMProviderError, LLMRequest
from pai.llm.route_health import RouteHealth
from pai.llm.router import LLMRouter


def test_failures_count_in_a_row_and_a_success_resets_them():
    h = RouteHealth()
    for _ in range(3):
        h.failed("chat", "airouter", "old-model", "HTTP 404\n  Not Found")
    (o,) = h.snapshot()
    assert o.consecutive_failures == 3 and o.calls == 3 and o.last_error == "HTTP 404 Not Found"
    h.succeeded("chat", "airouter", "old-model")
    assert h.snapshot()[0].consecutive_failures == 0 and h.snapshot()[0].last_error == ""


def test_a_new_model_on_the_route_starts_clean_and_old_entries_are_not_reported():
    h = RouteHealth()
    h.failed("chat", "airouter", "old-model", "404")
    assert [o.route for o in h.snapshot({"chat": ("airouter", "old-model")})] == ["chat"]
    assert h.snapshot({"chat": ("airouter", "new-model")}) == []  # the route moved: the old failures are not news
    h.failed("chat", "airouter", "new-model", "boom")
    assert h.snapshot()[0].consecutive_failures == 1 and h.snapshot()[0].model == "new-model"


def _router(fail_with: Exception | None):
    r = object.__new__(LLMRouter)
    r._reasoning, r._reasoning_support, r._schema_refused = {}, {}, set()
    r.usage_guard = None
    r.route_health = RouteHealth()

    class Provider:
        async def generate(self, request):
            if fail_with is not None:
                raise fail_with
            return SimpleNamespace(content="ok", finish_reason="stop", metadata={}, usage=None)

    r.resolve_route = lambda route=None: SimpleNamespace(provider="airouter", model="m")
    r.get_provider = lambda name: Provider()
    r._check_context = lambda req, route: {}
    r._after_response = lambda *a, **k: None
    return r


def _req():
    return LLMRequest(messages=[LLMMessage(role="user", content="hi")])


async def test_the_router_records_provider_failures_and_successes_per_route():
    r = _router(LLMProviderError("AIRouter HTTP 404"))
    for _ in range(2):
        with pytest.raises(LLMProviderError):
            await r.generate_request(_req(), route="chat")
    (o,) = r.route_health.snapshot()
    assert (o.route, o.provider, o.model, o.consecutive_failures) == ("chat", "airouter", "m", 2)
    assert "HTTP 404" in o.last_error
    ok = _router(None)
    await ok.generate_request(_req(), route="chat")
    assert ok.route_health.snapshot()[0].consecutive_failures == 0


async def test_a_prompt_too_large_is_not_the_models_fault():
    r = _router(PromptTooLarge("chat", "m", 1000, 2000, 1000))
    with pytest.raises(PromptTooLarge):
        await r.generate_request(_req(), route="chat")
    assert r.route_health.snapshot() == []


async def test_a_failed_stream_counts_and_a_finished_one_resets():
    r = _router(None)

    async def broken(request):
        raise LLMProviderError("AIRouter stream error: HTTP 404")
        yield  # pragma: no cover - makes this an async generator

    async def fine(request):
        yield SimpleNamespace(delta="hi", finish_reason="stop", usage=None)

    provider = SimpleNamespace(stream=broken)
    r.get_provider = lambda name: provider
    with pytest.raises(LLMProviderError):
        async for _ in r.stream_request(_req(), route="chat"):
            pass
    assert r.route_health.snapshot()[0].consecutive_failures == 1
    provider.stream = fine
    async for _ in r.stream_request(_req(), route="chat"):
        pass
    assert r.route_health.snapshot()[0].consecutive_failures == 0
