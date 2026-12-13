"""PAI-LLM-009: a 'length' stop caused by a full context window is not retried with a bigger max_tokens
(trace 5804adb9: 16,299 prompt tokens on a 16,384 window was reported as a max_tokens truncation)."""

from types import SimpleNamespace

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401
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
            async def __aenter__(s):
                return _Span()

            async def __aexit__(s, *e):
                return False

        return C()


def _decomposer(monkeypatch, truncation):
    calls = []

    class LLM:
        async def generate_request(self, req, route=None):
            calls.append(req.max_tokens)
            return SimpleNamespace(
                content='[\n  {"id": "task_1"', finish_reason="length", metadata={"truncation": truncation}
            )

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
    d = GoalDecomposer(
        LLM(),
        Router(),
        None,
        None,
        PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
        Tracker(),
        Guard(),
    )
    return d, calls


async def test_context_full_is_reported_as_such_and_not_retried(monkeypatch):
    d, calls = _decomposer(monkeypatch, CONTEXT_FULL)
    with pytest.raises(ContextFull) as e:
        await d.decompose("list my files", {"user_id": "u"})
    assert len(calls) == 1  # no doubled-max_tokens retry
    assert "context window" in str(e.value) and "raise max_tokens" not in str(e.value)


async def test_an_output_cap_stop_still_retries_once_with_double(monkeypatch):
    d, calls = _decomposer(monkeypatch, OUTPUT_CAP)
    with pytest.raises(ValueError, match="truncated at max_tokens"):
        await d.decompose("list my files", {"user_id": "u"})
    assert len(calls) == 2 and calls[1] == calls[0] * 2


# ── PAI-MEM-007: a PromptTooLarge is answered by shrinking the prompt once and asking again ──

from pai.llm.context_window import PromptTooLarge


def _shrinking_decomposer(monkeypatch, history_lines=12, always_too_big=False):
    seen = []
    prompts = []

    class LLM:
        async def generate_request(self, req, route=None):
            text = req.messages[0].content
            seen.append(len(text))
            prompts.append(text)
            if len(seen) == 1 or always_too_big:
                raise PromptTooLarge("planner", "m", 16384, 16299, 700)
            return SimpleNamespace(
                content='[{"id":"task_1","name":"x","capability":"files.list","type":"one_shot","parameters":{}}]',
                finish_reason="stop",
                metadata={},
            )

    class Router:
        async def describe_capabilities_with_schema(self, user_id):
            return dict(CAPS)

    class Guard:
        def inspect_request(self, **kw):
            return SimpleNamespace(
                user_text=kw.get("user_text", ""),
                memory_block=kw.get("memory_block", ""),
                history_block=kw.get("history_block", ""),
                tool_results_block=kw.get("tool_results_block", ""),
            )

        def sanitize_response(self, raw_text, **kw):
            return SimpleNamespace(clean_text=raw_text)

    class Tracker:
        async def record(self, **kw): ...

    class Repo:
        async def recent_messages(self, session_id, user_id=None, limit=10):
            return [SimpleNamespace(role="user", content="word " * 80) for _ in range(history_lines)]

    monkeypatch.setattr(gd, "get_tracer", lambda: _Tracer())
    d = GoalDecomposer(
        LLM(),
        Router(),
        None,
        Repo(),
        PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)),
        Tracker(),
        Guard(),
    )
    d.captured = prompts
    return d, seen


async def test_a_too_large_prompt_is_shrunk_once_and_the_plan_succeeds(monkeypatch):
    d, seen = _shrinking_decomposer(monkeypatch)
    tasks = await d.decompose("list my files", {"user_id": "u", "session_id": "s"})
    assert [t.capability for t in tasks] == ["files.list"]
    assert len(seen) == 2 and seen[1] < seen[0]  # asked again with a shorter prompt


async def test_still_too_large_after_one_shrink_keeps_the_clear_error(monkeypatch):
    d, seen = _shrinking_decomposer(monkeypatch, always_too_big=True)
    with pytest.raises(PromptTooLarge):
        await d.decompose("list my files", {"user_id": "u", "session_id": "s"})
    assert len(seen) == 2  # one shrink, one retry, then the clear error


async def test_the_first_stage_results_survive_the_shrink_and_ask_again(monkeypatch):
    """Staged planning: the second stage's planner prompt keeps its RESULTS block and plan.continue offer when the
    prompt had to be shrunk and rendered again."""
    d, _seen = _shrinking_decomposer(monkeypatch)
    d.staged_planning = True
    await d.decompose(
        "open the biggest log",
        {
            "user_id": "u",
            "session_id": "s",
            "stage": 1,
            "max_stages": 3,
            "stage_results": "- task_1 (files.list) returned: big.log",
        },
    )
    assert len(d.captured) == 2
    for text in d.captured:  # the first render and the shrunk one
        assert "RESULTS OF THE FIRST STAGE" in text and "big.log" in text and "PLANNING IN STAGES" in text
