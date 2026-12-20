"""planning.goal_decomposition v1.3.11: the wording that fixes the planner defects of the live scenarios (ISS-0298)."""

from pai.config.models.prompts import PromptRegistryConfig
from pai.prompts.registry import PromptRegistry

BASE = dict(
    goal="how much is 18% of 4560",
    capabilities_block="- calc.eval",
    memory_block="",
    history_block="",
    is_retry=False,
    user_tz="UTC",
    current_time="2026-12-14T00:00:00+00:00",
    chat_capability_id="chat.reply",
    chat_ask_capability_id="chat.ask",
    source_device="",
)


def _get(version=None):
    return PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)).get(
        "planning.goal_decomposition", version=version
    )


def test_the_current_version_has_the_capability_choice_and_no_ask_rules():
    text = _get().render(**BASE)
    assert _get().version == "v1.3.20"  # v1.3.18 laid out for prompt caching (v1.3.19), step names as actions (v1.3.20)
    # v1.3.18: the capability choice is rule 4 ("the capability made for the job"), the no-ask rules sit with questions
    assert "When a listed capability exists for the job, use it, not a shell command" in text
    # v1.3.16: calc.eval and usage.get lines dropped (their descriptions say the same); time.now stays (family rule)
    assert "`calc.eval` (never `shell.exec`" not in text and "`time.now`" in text
    assert "for what a\n  capability can find out" in text
    assert "for permission (the system asks before anything sensitive)" in text
    assert "`location.get` first (on their phone), then the `maps.*` step" in text
    assert "PICK THE CAPABILITY MADE FOR THE JOB" in _get("v1.3.16").render(**BASE)
    old = _get("v1.3.15").render(**BASE)
    assert "`calc.eval` (never `shell.exec`" in old and "`usage.get`" in old


def test_the_reference_rules_name_lists_authored_text_and_the_transfer_limit():
    text = _get().render(task_references=True, **BASE)
    assert "A LIST result" in text and "/results/0/title" in text
    assert "Text YOU author" in text
    assert "a listing entry can never be" in text and "`plan.continue` is offered" in text


def test_without_references_the_reference_rules_stay_out():
    text = _get().render(**BASE)
    assert "A LIST result" not in text and "Text YOU author" not in text


def test_the_previous_version_is_still_loadable_for_comparison():
    assert "PICK THE CAPABILITY MADE FOR THE JOB" not in _get("v1.3.10").render(**BASE)


def test_v1312_names_text_render_list_as_the_way_to_save_a_list():
    text = _get().render(task_references=True, **BASE)
    assert "`text.render_list`" in text and "reference its `/text`" in text and "never fills a text parameter" in text
    old = _get("v1.3.11").render(task_references=True, **BASE)
    assert "text.render_list" not in old
