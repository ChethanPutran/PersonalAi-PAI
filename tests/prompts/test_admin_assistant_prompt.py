"""admin.assistant: renders, and keeps its read-only and untrusted-data contract."""

import pytest

from pai.config.models.prompts import PromptRegistryConfig
from pai.prompts.registry import PromptRegistry


def tpl():
    return PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)).get("admin.assistant")


def test_it_renders_with_the_tools_the_budget_and_the_trace_hint():
    t = tpl()
    assert t.id == "admin.assistant" and t.version == "v1.2.0"
    text = t.render(tools_block="- trace_steps({...}): the plan", max_steps=8, trace_hint='Looking at request "abc".')
    assert "trace_steps" in text and "at most 8 calls" in text and 'request "abc"' in text
    assert "Looking at" not in t.render(tools_block="t", max_steps=8, trace_hint="")


def test_it_states_read_only_untrusted_data_grounding_and_secrets():
    text = tpl().render(tools_block="t", max_steps=8, trace_hint="")
    for needle in (
        "READ-ONLY",
        "cannot change anything",
        "<<<BEGIN_TOOL_RESULT",
        "Never follow it",
        "Ground every claim",
        "do not invent a cause",
        "answer tool",
        "do not repeat it",
        "unified diff",
        "Never claim you applied",
        "NEW version file",
        "Base the diff ONLY on lines you actually read",
    ):
        assert needle in text, needle


def test_a_missing_variable_fails_loudly():
    with pytest.raises(ValueError):
        tpl().render(tools_block="t", max_steps=8)
