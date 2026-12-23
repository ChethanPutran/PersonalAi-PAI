"""planning.goal_decomposition v1.3.17: the `foreach` rule (PAI-ORCH-034 phase 2) shows only with task_foreach on,
whatever families are shown, and v1.3.16 is otherwise unchanged."""

from pai.prompts.registry import PromptRegistry, PromptRegistryConfig

BASE = dict(
    goal="the first 5 lines of every log bigger than 1 MB",
    capabilities_block="- files.list\n- files.read\n- data.select",
    memory_block="",
    history_block="",
    is_retry=False,
    user_tz="UTC",
    current_time="2026-12-15T00:00:00+00:00",
    chat_capability_id="chat.reply",
    chat_ask_capability_id="chat.ask",
    source_device=None,
)
RULE = '"foreach": {"task": "<id of the list step>", "path": "/items"}'


def _get(version=None):
    return PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)).get(
        "planning.goal_decomposition", version=version
    )


def test_the_current_version_carries_the_rule():
    # v1.3.18 = the core rewrite; then the requirement checklist (v1.3.19), layout (v1.3.20), step names (v1.3.21)
    assert _get().version == "v1.3.22"


def test_the_rule_shows_only_when_foreach_is_on():
    on = _get().render(task_references=True, task_foreach=True, foreach_max_items=20, **BASE)
    assert RULE in on and '{"$item": "/name"}' in on and '"aggregate": "collect"' in on
    assert "at most\n  20 items" in on or "at most 20 items" in " ".join(on.split())
    assert RULE not in _get().render(task_references=True, **BASE)  # variable missing: off
    assert RULE not in _get().render(task_references=True, task_foreach=False, **BASE)
    assert RULE not in _get().render(task_references=False, task_foreach=True, foreach_max_items=20, **BASE)


def test_the_rule_does_not_depend_on_the_shown_families():
    on = _get().render(task_references=True, task_foreach=True, foreach_max_items=5, families=["files", "chat"], **BASE)
    assert RULE in on and "at most 5 items" in " ".join(on.split())


def test_with_foreach_off_v1_3_17_is_v1_3_16():
    for kw in ({}, {"task_references": True}, {"task_references": True, "families": ["files", "data", "chat"]}):
        assert _get("v1.3.17").render(**kw, **BASE) == _get("v1.3.16").render(**kw, **BASE)
