"""A streamed reply is traced: model, time to first token, tokens and cost, and an early stop is visible."""

import pytest

from pai.common.enums.llm import LLMModel, LLMProviderName
from pai.config.models.llm import LLMProviderConfig
from pai.llm.models import LLMMessage, LLMRequest, LLMStreamChunk, LLMUsage
from pai.llm.router import LLMRouter
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture(autouse=True)
def _restore_tracer():
    before = get_tracer()
    yield
    set_tracer(before)


class FakeProvider:
    def __init__(self, chunks, boom=False):
        self.chunks, self.boom = chunks, boom

    async def stream(self, request):
        for c in self.chunks:
            yield c
        if self.boom:
            raise RuntimeError("upstream closed")


def _router(provider):
    r = LLMRouter(LLMProviderConfig(provider=LLMProviderName.OPENAI, api_key="k", model_name=LLMModel.GPT_4))
    r._providers[r.default_route.provider] = provider
    return r


def _req():
    return LLMRequest(messages=[LLMMessage(role="user", content="hi")])


def _spans(store):
    return [e for e in store.get_trace("tr") if e.kind == "span.end" and e.name == "router.stream_request"]


async def _setup_and_run(provider, consume=None):
    store = TraceStore(persist_dir=None)
    tracer = Tracer(store)
    set_tracer(tracer)
    with tracer.start_trace("run", trace_id="tr"):
        async with tracer.span("orchestrator.chat_reply") as parent:
            stream = _router(provider).stream_request(_req())
            try:
                async for i, _ in _enumerate(stream):
                    if consume is not None and i + 1 >= consume:
                        break
            finally:
                await stream.aclose()
    return store, parent


async def _enumerate(stream):
    i = 0
    async for c in stream:
        yield i, c
        i += 1


async def test_a_streamed_reply_records_model_first_token_chunks_and_usage_under_the_calling_span():
    usage = LLMUsage(prompt_tokens=10, completion_tokens=4, total_tokens=14, cost_usd=0.0002, cost_source="configured")
    chunks = [
        LLMStreamChunk(delta="Hel"),
        LLMStreamChunk(delta="lo"),
        LLMStreamChunk(finish_reason="stop", usage=usage),
    ]
    store, parent = await _setup_and_run(FakeProvider(chunks))
    (ev,) = _spans(store)
    a = ev.attributes
    assert ev.parent_span_id == parent.span_id and ev.error is None
    assert a["chunk_count"] == 3 and a["response_chars"] == 5 and a["finish_reason"] == "stop"
    assert a["total_tokens"] == 14 and a["cost_usd"] == 0.0002 and a["model"] and "first_token_ms" in a


async def test_a_consumer_that_stops_early_leaves_a_cancelled_span_not_an_error():
    chunks = [LLMStreamChunk(delta="a"), LLMStreamChunk(delta="b"), LLMStreamChunk(delta="c")]
    store, _ = await _setup_and_run(FakeProvider(chunks), consume=1)
    (ev,) = _spans(store)
    assert ev.error is None and ev.attributes["finish_reason"] == "cancelled" and ev.attributes["chunk_count"] == 1


async def test_a_provider_failure_marks_the_span_failed():
    store = TraceStore(persist_dir=None)
    tracer = Tracer(store)
    set_tracer(tracer)
    with tracer.start_trace("run", trace_id="tr"):
        with pytest.raises(RuntimeError):
            async for _ in _router(FakeProvider([LLMStreamChunk(delta="a")], boom=True)).stream_request(_req()):
                pass
    (ev,) = _spans(store)
    assert ev.error == "RuntimeError: upstream closed"


async def test_outside_a_trace_nothing_is_recorded_and_the_stream_still_works():
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    got = [c async for c in _router(FakeProvider([LLMStreamChunk(delta="x")])).stream_request(_req())]
    assert [c.delta for c in got] == ["x"] and store.get_trace("tr") == []
