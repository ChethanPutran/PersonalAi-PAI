from pai.config.models.prompts import PromptRegistryConfig
from pai.prompts.registry import PromptRegistry

BASE = dict(goal="summarise and save", capabilities_block="- llm_reason", memory_block="", history_block="",
            is_retry=False, user_tz="UTC", current_time="2026-12-08T00:00:00+00:00",
            chat_capability_id="chat.reply", chat_ask_capability_id="chat.ask", source_device="")


def _get(version=None):
    return PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)).get("planning.goal_decomposition", version=version)


def test_reference_rules_appear_only_when_the_feature_is_on():
    t = _get()
    assert t.version == "v1.2.6"
    assert "USING ONE TASK'S RESULT" not in t.render(**BASE)                           # variable missing: off
    assert "USING ONE TASK'S RESULT" not in t.render(task_references=False, **BASE)
    on = t.render(task_references=True, **BASE)
    assert "USING ONE TASK'S RESULT" in on and '"$ref"' in on
    assert "shell commands, input control, file transfers" in on and "camera.capture" in on and "never put text into a parameter that names a file" in on.lower()


def test_with_the_feature_off_the_prompt_is_the_previous_one():
    off = _get().render(task_references=False, **BASE)
    for section in ("USING ONE TASK'S RESULT", "PLAN CORRECTION", "## DEVICES", "CHOOSING A DEVICE"):
        assert section not in off, section
    assert "<<<BEGIN_USER_GOAL>>>" in off and "AMBIGUITY" in off


def test_the_reference_section_tells_the_planner_to_use_the_result_line():
    on = _get().render(task_references=True, **BASE)
    assert "`result:` line" in on and "/iso" in on


def test_v126_rules_for_inline_references_path_parameters_and_sending_a_created_file():
    on = _get().render(task_references=True, **BASE)
    assert "WHOLE value of a parameter" in on and "Never write one inside a string" in on
    assert "NEVER takes text from another task's" in on and "files.list" in on and "`chat.ask`" in on
    assert "`files.write` at a path written" in on and "`transfer.send` never takes" in on
    off = _get().render(task_references=False, **BASE)
    assert "NEVER takes text" not in off and "WHOLE value of a parameter" not in off
