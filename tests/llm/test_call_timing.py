"""Time to first token, time between tokens and throughput of a model call, as the trace records them."""

import asyncio
import json

import httpx
import pytest

from pai.config.models.llm import LLMProviderConfig
from pai.llm.models import LLMMessage, LLMRequest
from pai.llm.provider import LLMProviderError, create_provider, wire_capture
from pai.llm.timing import TokenTiming

SSE = {"content-type": "text/event-stream"}
USAGE = {"id": "a1", "choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}}


def delta(**fields):
    finish = fields.pop("finish", None)
    return {"id": "a1", "choices": [{"delta": fields, "finish_reason": finish}]}


class Body(httpx.AsyncByteStream):
    """Server-sent events with a pause before each."""

    def __init__(self, *events, pause=0.02):
        self.events, self.pause = events, pause

    async def __aiter__(self):
        for event in self.events:
            await asyncio.sleep(self.pause)
            yield f"data: {event if isinstance(event, str) else json.dumps(event)}\n\n".encode()


def provider(*responses, **config):
    p = create_provider(LLMProviderConfig(provider="local", model="m", max_retries=2, **config))
    left, seen = list(responses), []

    def handler(request):
        seen.append(json.loads(request.content))
        return left.pop(0)

    p._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return p, seen


@pytest.fixture
def traced(monkeypatch):
    """The attributes of every finished model call."""
    calls = []

    class Tracer:
        def log_llm_call(self, *, response=None, extra=None, **_):
            if response is not None:
                calls.append(extra or {})

    monkeypatch.setattr("pai.llm.provider.get_tracer", Tracer)
    return calls


def ask():
    return LLMRequest(messages=[LLMMessage(role="user", content="hi")])


async def test_a_whole_answer_is_read_as_a_stream_and_timed(traced):
    body = Body(delta(content="a "), delta(content="b "), delta(content="c", finish="stop"), USAGE, "[DONE]")
    p, seen = provider(httpx.Response(200, stream=body, headers=SSE))
    answer = await p.generate(ask())
    assert (answer.content, answer.finish_reason, answer.metadata["id"]) == ("a b c", "stop", "a1")
    assert answer.usage.completion_tokens == 3 and seen[0]["stream"] is True
    timing = traced[0]
    assert timing["ttft_ms"] >= 15 and timing["avg_token_ms"] >= 10 and timing["tokens_per_second"] > 0
    assert "first_text_ms" not in timing


async def test_thinking_counts_as_the_first_token(traced):
    body = Body(delta(reasoning_content="hm"), delta(content="yes", finish="stop"), USAGE, "[DONE]")
    p, _ = provider(httpx.Response(200, stream=body, headers=SSE))
    assert (await p.generate(ask())).content == "yes"
    assert traced[0]["first_text_ms"] > traced[0]["ttft_ms"]


async def test_reasoning_time_and_the_servers_own_token_count(traced):
    usage = {**USAGE, "usage": {**USAGE["usage"], "completion_tokens_details": {"reasoning_tokens": 2}}}
    body = Body(
        delta(reasoning_content="hm "), delta(reasoning_content="hm"), delta(content="yes", finish="stop"), usage, "[DONE]"
    )
    p, _ = provider(httpx.Response(200, stream=body, headers=SSE))
    await p.generate(ask())
    assert traced[0]["reasoning_tokens"] == 2 and "reasoning_tokens_estimated" not in traced[0]
    assert traced[0]["reasoning_ms"] >= 30


async def test_reasoning_tokens_are_estimated_when_the_server_sends_no_count(traced):
    body = Body(delta(reasoning_content="aaaaaa"), delta(content="bbb", finish="stop"), USAGE, "[DONE]")
    p, _ = provider(httpx.Response(200, stream=body, headers=SSE))
    [c async for c in p.stream(ask())]
    assert (traced[0]["reasoning_tokens"], traced[0]["reasoning_tokens_estimated"]) == (2, True)


async def test_no_reasoning_gives_no_reasoning_figures(traced):
    p, _ = provider(httpx.Response(200, stream=Body(delta(content="a", finish="stop"), USAGE, "[DONE]"), headers=SSE))
    await p.generate(ask())
    assert not [k for k in traced[0] if k.startswith("reasoning")]


def test_a_model_cut_off_while_thinking_still_has_its_reasoning_time():
    t = TokenTiming(started=0.0, first=1.0, first_thinking=1.0, last=4.0, pieces=9, thinking_chars=90)
    assert t.attributes(30, 4000)["reasoning_ms"] == 3000.0 and t.attributes(30, 4000)["reasoning_tokens"] == 30


async def test_the_chat_stream_is_timed_the_same_way(traced):
    body = Body(delta(reasoning="hm"), delta(content="a"), delta(content="b", finish="stop"), USAGE, "[DONE]")
    p, _ = provider(httpx.Response(200, stream=body, headers=SSE))
    assert "".join([c.delta async for c in p.stream(ask())]) == "ab"
    assert {"ttft_ms", "first_text_ms", "avg_token_ms", "tokens_per_second"} <= traced[0].keys()


async def test_a_server_that_answers_whole_still_works_without_a_first_token(traced):
    whole = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": USAGE["usage"]}
    p, _ = provider(httpx.Response(200, json=whole))
    assert (await p.generate(ask())).content == "ok"
    assert "ttft_ms" not in traced[0] and traced[0]["tokens_per_second"] > 0


async def test_half_an_answer_is_retried_not_returned(traced, monkeypatch):
    good = Body(delta(content="all of it", finish="stop"), "[DONE]")
    p, seen = provider(
        httpx.Response(200, stream=Body(delta(content="half")), headers=SSE),
        httpx.Response(200, stream=good, headers=SSE),
    )
    pause = asyncio.sleep
    monkeypatch.setattr("pai.llm.provider.asyncio.sleep", lambda s: pause(0))
    assert (await p.generate(ask())).content == "all of it" and len(seen) == 2


async def test_the_time_limit_covers_the_whole_answer():
    p, _ = provider(httpx.Response(200, stream=Body(*[delta(content="x")] * 50, pause=0.02), headers=SSE), timeout=0.15)
    p.max_attempts = 1
    with pytest.raises(LLMProviderError):
        await p.generate(ask())


async def test_the_admin_test_window_still_sees_the_raw_reply():
    whole = {"choices": [{"message": {"content": "ok", "extra": 1}, "finish_reason": "stop"}]}
    p, seen = provider(httpx.Response(200, json=whole))
    capture = {}
    token = wire_capture.set(capture)
    try:
        await p.generate(ask())
    finally:
        wire_capture.reset(token)
    assert "stream" not in seen[0] and capture["response"] == {"status": 200, "body": whole}


def test_one_piece_or_no_token_count_gives_no_pace():
    t = TokenTiming(started=0.0, first=1.0, first_text=1.0, last=1.0, pieces=1)
    assert t.attributes(50, 2000) == {"ttft_ms": 1000.0, "tokens_per_second": 25.0}
    assert t.attributes(None, 2000) == {"ttft_ms": 1000.0}
    t = TokenTiming(started=0.0, first=1.0, first_text=1.0, last=3.0, pieces=5)
    assert t.attributes(101, 4000) == {"ttft_ms": 1000.0, "avg_token_ms": 20.0, "tokens_per_second": 25.2}
