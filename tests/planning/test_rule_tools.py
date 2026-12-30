"""The planner prompt never recommends a tool the planner was not offered (ISS-0491)."""

import pytest

from pai.config.models.prompts import PromptRegistryConfig
from pai.planning.capability_select import named_in
from pai.planning.rule_tools import with_rule_tools
from pai.prompts.registry import PromptRegistry

AVAILABLE = {
    name: {"description": name}
    for name in (
        "chat.reply",
        "files.grep",
        "files.hash",
        "files.list",
        "files.read",
        "files.write",
        "notifications.send",
        "camera.capture",
        "text.summarize",
        "text.translate",
        "transfer.send",
    )
}


@pytest.fixture(scope="module")
def prompts():
    return PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True))


def _offered(prompts, *shown):
    template = prompts.get("planning.goal_decomposition")
    return with_rule_tools({c: AVAILABLE[c] for c in shown}, AVAILABLE, template, task_references=True, staged=True)


def test_a_tool_the_shown_rules_recommend_is_offered_with_them(prompts):
    """Production, 2026-12-30: the selector kept `files.list` and dropped `files.grep`, the tool of the worked example."""
    offered = _offered(prompts, "chat.reply", "files.list", "transfer.send", "text.summarize")
    assert {"files.grep", "files.write"} <= offered.keys()
    assert "files.hash" not in offered  # same family, but no rule names it: the choice stands


def test_a_family_that_was_not_chosen_stays_out(prompts):
    offered = _offered(prompts, "chat.reply", "files.list")
    assert not {"camera.capture", "transfer.send", "text.summarize"} & offered.keys()
    assert _offered(prompts, "chat.reply").keys() == {"chat.reply"}


def test_the_rules_never_ask_for_a_notification_step(prompts):
    """A transfer tells the user itself; the old rule named `notifications.send` also when nobody offered it."""
    shown = ["chat", "files", "transfer", "text", "artifact", "notifications"]
    blank = dict(goal="G", capabilities_block="", memory_block="", history_block="", is_retry=False, user_tz="UTC",
                 current_time="", chat_capability_id="chat.reply", chat_ask_capability_id="chat.ask", source_device="",
                 families=shown, task_references=True, staged_planning=True)  # fmt: skip
    rules = prompts.get("planning.goal_decomposition").render(**blank)
    assert "notifications.send" not in named_in([rules], AVAILABLE)
    assert '"notify me when it arrives" needs no step' in rules
