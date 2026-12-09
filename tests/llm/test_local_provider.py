"""The `local` provider: an OpenAI-compatible server on this machine (vLLM, Ollama). No API key needed.
Hermetic (httpx MockTransport)."""
from __future__ import annotations

import httpx
import pytest

from pai.common.enums.llm import LLMProviderName
from pai.config.models.llm import LLMProviderConfig
from pai.llm.models import LLMMessage, LLMRequest
from pai.llm.provider import (LLM_PROVIDER_CLASSES, AIRouterProvider, LLMConfigurationError, LocalProvider,
                              create_provider)

OK = httpx.Response(200, json={
    "id": "c1", "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}})


def make(**kw) -> LocalProvider:
    base = dict(provider="local", model="Qwen/Qwen3-32B-AWQ", max_retries=1)
    return create_provider(LLMProviderConfig(**{**base, **kw}))


def attach(p, response=OK):
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        return response

    p._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return seen


def req() -> LLMRequest:
    return LLMRequest(messages=[LLMMessage(role="user", content="hi")])


def test_factory_builds_it_without_an_api_key_and_with_the_vllm_default_endpoint():
    p = make()
    assert LLM_PROVIDER_CLASSES[LLMProviderName.LOCAL] is LocalProvider
    assert p.name is LLMProviderName.LOCAL and p.api_key is None
    assert p._endpoint == "http://localhost:8001/v1/chat/completions"


def test_base_url_override_for_ollama_and_trailing_slash():
    assert make(base_url="http://localhost:11434/v1/")._endpoint == "http://localhost:11434/v1/chat/completions"


def test_hosted_providers_still_require_a_key():
    with pytest.raises(LLMConfigurationError):
        create_provider(LLMProviderConfig(provider="airouter", model="x/y"))
    assert AIRouterProvider.requires_api_key is True


@pytest.mark.asyncio
async def test_generate_sends_no_authorization_header_and_the_served_model_name():
    p = make()
    seen = attach(p)
    r = await p.generate(req())
    assert r.content == "hello" and r.provider is LLMProviderName.LOCAL
    assert "authorization" not in seen[0].headers
    assert b'"model":"Qwen/Qwen3-32B-AWQ"' in seen[0].content.replace(b" ", b"")


@pytest.mark.asyncio
async def test_a_key_is_sent_as_bearer_when_the_server_wants_one():
    p = make(api_key="secret")
    seen = attach(p)
    await p.generate(req())
    assert seen[0].headers["authorization"] == "Bearer secret"


@pytest.mark.asyncio
async def test_connection_refused_is_a_provider_error_not_a_crash():
    p = make()

    def boom(request):
        raise httpx.ConnectError("refused")

    p._http = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    from pai.llm.provider import LLMProviderError
    with pytest.raises(LLMProviderError):
        await p.generate(req())
