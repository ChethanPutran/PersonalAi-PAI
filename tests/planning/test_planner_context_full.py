"""PAI-LLM-009: a 'length' stop caused by a full context window is not retried with a bigger max_tokens
(trace 5804adb9: 16,299 prompt tokens on a 16,384 window was reported as a max_tokens truncation)."""
import pai.orchestration.builtin_plugin_list  # noqa: F401
from types import SimpleNamespace

import pytest

import pai.planning.goal_decomposer as gd
from pai.config.models.prompts import PromptRegistryConfig
from pai.llm.context_window import CONTEXT_FULL, OUTPUT_CAP, ContextFull
from pai.planning.goal_decomposer import GoalDecomposer
from pai.prompts.registry import PromptRegistry

P = {"type": "object", "properties": {}}
CAPS = {"files.list": {"description": "List directory contents", "parameters": P}}


class _Span:
    def set_attribute(self, *a): ...
    def set_error(self, *a): ...


class _Tracer:
    def span(self, *a, **k):
        class C:
            async def __aenter__(s): return _Span()
            async def __aexit__(s, *e): return False
        return C()


def _decomposer(monkeypatch, truncation):
    calls = []

    class LLM:
        async def generate_request(self, req, route=None):
            calls.append(req.max_tokens)
            return SimpleNamespace(content='[\n  {"id": "task_1"', finish_reason="length",
                                   metadata={"truncation": truncation})

    class Router:
        async def describe_capabilities_with_schema(self, user_id):
            return dict(CAPS)

    class Guard:
        def inspect_request(self, **kw):
            return SimpleNamespace(user_text=kw.get("user_text", ""), memory_block="", history_block="")

        def sanitize_response(self, raw_text, **kw):
            return SimpleNamespace(clean_text=raw_text)

    class Tracker:
        async def record(self, **kw): ...

    monkeypatch.setattr(gd, "get_tracer", lambda: _Tracer())
    d = GoalDecomposer(LLM(), Router(), None, None,
                       PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)), Tracker(), Guard())
    return d, calls


async def test_context_full_is_reported_as_such_and_not_retried(monkeypatch):
    d, calls = _decomposer(monkeypatch, CONTEXT_FULL)
    with pytest.raises(ContextFull) as e:
        await d.decompose("list my files", {"user_id": "u"})
    assert len(calls) == 1                                   # no doubled-max_tokens retry
    assert "context window" in str(e.value) and "raise max_tokens" not in str(e.value)


async def test_an_output_cap_stop_still_retries_once_with_double(monkeypatch):
    d, calls = _decomposer(monkeypatch, OUTPUT_CAP)
    with pytest.raises(ValueError, match="truncated at max_tokens"):
        await d.decompose("list my files", {"user_id": "u"})
    assert len(calls) == 2 and calls[1] == calls[0] * 2
