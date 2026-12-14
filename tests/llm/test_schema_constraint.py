"""LLMRequest.json_schema: sent as response_format only to a provider known to take it; a refusal falls back (ISS-0313)."""

from types import SimpleNamespace

import pytest

from pai.llm.provider import LLMMessage, LLMProviderError, LLMRequest
from pai.llm.router import LLMRouter

SCHEMA = {"type": "array", "items": {"type": "object"}}


def _router(provider="local", fail_with=None):
    r = object.__new__(LLMRouter)  # no provider construction needed: a fake one is installed
    r._reasoning, r._reasoning_support, r._schema_refused = {}, {}, set()
    r.usage_guard = None
    seen: list[dict] = []

    class Provider:
        async def generate(self, request):
            seen.append(dict(request.extra))
            if fail_with and "response_format" in request.extra:
                raise LLMProviderError(fail_with)
            return SimpleNamespace(content="[]", finish_reason="stop", metadata={}, usage=None)

    r.resolve_route = lambda route=None: SimpleNamespace(provider=provider, model="m")
    r.get_provider = lambda name: Provider()
    r._check_context = lambda req, route: {}
    r._after_response = lambda *a, **k: None
    return r, seen


def _req(**kw):
    return LLMRequest(messages=[LLMMessage(role="user", content="hi")], json_schema=SCHEMA, **kw)


def test_only_a_known_provider_gets_the_wire_parameter():
    r, _ = _router()
    local, other = _req(), _req()
    assert r._apply_constraint(local, "local") and local.extra["response_format"]["json_schema"]["schema"] == SCHEMA
    assert not r._apply_constraint(other, "openai") and other.extra == {}
    assert not r._apply_constraint(LLMRequest(messages=[LLMMessage(role="user", content="x")]), "local")
    own = _req(extra={"response_format": {"type": "json_object"}})
    assert not r._apply_constraint(own, "local") and own.extra["response_format"] == {"type": "json_object"}


async def test_the_constraint_reaches_the_provider():
    r, seen = _router()
    await r.generate_request(_req())
    assert seen[0]["response_format"]["type"] == "json_schema"


async def test_a_refusing_server_gets_one_retry_without_and_is_not_asked_again():
    r, seen = _router(fail_with="Local LLM HTTP 400 (invalid request): response_format json_schema is not supported")
    await r.generate_request(_req())
    assert ["response_format" in e for e in seen] == [True, False]
    assert "local" in r._schema_refused
    await r.generate_request(_req())
    assert ["response_format" in e for e in seen] == [True, False, False]  # not even tried


async def test_other_errors_are_not_swallowed():
    r, seen = _router(fail_with="Local LLM HTTP 500: boom")
    with pytest.raises(LLMProviderError):
        await r.generate_request(_req())
    assert len(seen) == 1 and not r._schema_refused
