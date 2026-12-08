from pai.config.models.prompts import PromptRegistryConfig
from pai.prompts.registry import PromptRegistry

BASE = dict(goal="summarise and save", capabilities_block="- llm_reason", memory_block="", history_block="",
            is_retry=False, user_tz="UTC", current_time="2026-12-08T00:00:00+00:00",
            chat_capability_id="chat.reply", source_device="")


def _get(version=None):
    return PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)).get("planning.goal_decomposition", version=version)


def test_reference_rules_appear_only_when_the_feature_is_on():
    t = _get()
    assert t.version == "v1.2.2"
    assert "USING ONE TASK'S RESULT" not in t.render(**BASE)                           # variable missing: off
    assert "USING ONE TASK'S RESULT" not in t.render(task_references=False, **BASE)
    on = t.render(task_references=True, **BASE)
    assert "USING ONE TASK'S RESULT" in on and '"$ref"' in on
    assert "shell commands, input control, file transfers" in on and "camera.capture" in on and "never put text into a parameter that names a file" in on.lower()


def test_with_the_feature_off_the_prompt_is_the_previous_one():
    norm = lambda s: " ".join(s.split())
    assert norm(_get().render(task_references=False, **BASE)) == norm(_get("v1.1.2").render(**BASE))


def test_the_reference_section_tells_the_planner_to_use_the_result_line():
    on = _get().render(task_references=True, **BASE)
    assert "`result:` line" in on and "/iso" in on
