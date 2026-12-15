from pai.config.models.prompts import PromptRegistryConfig
from pai.prompts.registry import PromptRegistry

BASE = dict(
    goal="summarise and save",
    capabilities_block="- llm_reason",
    memory_block="",
    history_block="",
    is_retry=False,
    user_tz="UTC",
    current_time="2026-12-08T00:00:00+00:00",
    chat_capability_id="chat.reply",
    chat_ask_capability_id="chat.ask",
    source_device="",
)


def _get(version=None):
    return PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True)).get(
        "planning.goal_decomposition", version=version
    )


def test_reference_rules_appear_only_when_the_feature_is_on():
    t = _get()
    assert t.version == "v1.3.17"
    assert "PASSING A RESULT ON" not in t.render(**BASE)  # variable missing: off
    assert "PASSING A RESULT ON" not in t.render(task_references=False, **BASE)
    on = t.render(task_references=True, **BASE)
    assert "PASSING A RESULT ON" in on and '"$ref"' in on
    assert (
        "shell commands, input control, file transfers" in on
        and "camera.capture" in on
        and "never takes text from a result" in on
    )


def test_with_the_feature_off_the_prompt_is_the_previous_one():
    off = _get().render(task_references=False, **BASE)
    for section in ("PASSING A RESULT ON", "PLAN CORRECTION", "## DEVICES", '"device"'):
        assert section not in off, section
    assert "<<<BEGIN_USER_GOAL>>>" in off and "ASK ONLY WHAT NOTHING ELSE CAN TELL" in off


def test_the_reference_section_tells_the_planner_to_use_the_result_line():
    on = _get().render(task_references=True, **BASE)
    assert "`result:` line" in on and "/iso" in on


def test_v126_rules_for_inline_references_path_parameters_and_sending_a_created_file():
    on = _get().render(task_references=True, **BASE)
    assert "Write it as the WHOLE value" in on and "never inside a string" in on
    assert "Never other text from a result" in on and "files.list" in on and '"chat.ask"' in on
    assert "`files.write` the file at a path you write" in on and "`artifact.create`" in on
    off = _get().render(task_references=False, **BASE)
    assert "Never other text from a result" not in off and "the WHOLE value" not in off


def test_v130_has_the_three_questions_the_mistakes_and_the_choose_by_arguments_advice():
    # v1.3.16 dropped the three questions and the mistakes list (duplicates of rules and checker messages): kept on v1.3.15
    on = _get("v1.3.15").render(task_references=True, **BASE)
    assert "Before you write a `$ref`, answer three questions" in on and "WHAT does the parameter hold" in on
    assert "`content_2`" in on and "inside a list" in on  # several results into one text
    assert "`sort`" in on and "`files.grep`" in on and "`agent.start`" in on  # choose by arguments, else ask
    assert "`notifications.send`" in on and "never `schedule.create`" in on  # tell the user it arrived
    assert "Mistakes seen in real plans" in on and "files.search" not in on  # renamed to document.search
    assert "never a reference to the transfer" in on
    off = _get("v1.3.15").render(task_references=False, **BASE)
    assert "three questions" not in off and "Mistakes seen" not in off


def test_the_previous_version_is_still_available_unchanged():
    old = _get("v1.2.6").render(task_references=True, **BASE)
    assert "three questions" not in old and "NEVER takes text from another task's" in old


def test_v130_shows_grep_choosing_its_own_files():
    on = _get().render(task_references=True, **BASE)
    assert '"sort": "size", "max_files": 3' in on and "ONE `files.grep`" in on


def test_v130_allows_one_entry_of_a_listing_as_a_file():
    on = _get().render(task_references=True, **BASE)
    assert "`/entries/0`" in on and "ONE entry of a `files.list`" in on


def test_the_prompt_teaches_all_entries_of_a_listing_for_read_many():
    on = _get().render(task_references=True, **BASE)
    assert "`/entries/*`" in on and "files.read_many" in on
    assert "/entries/*" not in _get().render(task_references=False, **BASE)


def test_what_does_not_change_between_requests_comes_first_so_the_model_server_can_cache_it():
    """Trace 6faad075: 8.3k prompt tokens were prefilled on every call. Measured on the local model: 4.4 s with the old order,
    3.0 s when the unchanging text leads (prefix cache). Only the goal, time, capabilities, memory, devices and the plan
    correction vary, and they all come after the long static part."""
    t = _get()
    base = {**BASE, "task_references": True}
    a = t.render(**{**base, "goal": "find logs", "current_time": "T1", "capabilities_block": "CAPS A"})
    b = t.render(
        **{**base, "goal": "take a photo", "current_time": "T2", "capabilities_block": "CAPS B", "memory_block": "m"}
    )
    common = 0
    while common < min(len(a), len(b)) and a[common] == b[common]:
        common += 1
    assert common / len(a) > 0.9, f"only {common} of {len(a)} characters lead without change"
    assert a.rstrip().endswith("]") and a.index("## OUTPUT FORMAT") > a.index(
        "## USER GOAL"
    )  # the output format still comes last


def test_v135_stage_sections_appear_only_when_asked_and_the_old_text_is_unchanged():
    t = _get()
    base = t.render(task_references=True, **BASE)
    assert "PLANNING IN STAGES" not in base and "RESULTS OF THE FIRST STAGE" not in base
    staged = t.render(task_references=True, staged_planning=True, **BASE)
    assert "plan.continue" in staged and "RESULTS OF THE FIRST STAGE" not in staged
    second = t.render(task_references=True, stage_results="- task_1 (files.list) returned: a.log", **BASE)
    assert "RESULTS OF THE FIRST STAGE" in second and "a.log" in second and "PLANNING IN STAGES" not in second
    assert _get("v1.3.4").render(task_references=True, **BASE) == _get("v1.3.5").render(
        task_references=True, **BASE
    )  # off = exactly the previous text
    v1315 = _get("v1.3.15").render(task_references=True, **BASE)
    assert "Never make up an id" in v1315 and "Never make up an id" not in _get("v1.3.5").render(
        task_references=True, **BASE
    )
    assert "Never make up an id" not in base  # v1.3.16: the schedule.delete description says it


def test_v1_3_14_names_notes_fitting_references_and_capture_sends():
    from pathlib import Path

    text = Path("prompts/planning/goal_decomposition/v1.3.14.j2").read_text()
    for needle in (
        "`notes.create`",
        "A note is NOT a file",
        "never look it up with another step first",
        "/entries/0/name",
        "`outputPath`",
        "Never ask which device",
    ):
        assert needle in text, needle


def test_v1_3_15_teaches_data_select_and_text_format_briefly():
    """PAI-ORCH-034 phase 1: two short rules with one example each, shown only with references on; the rest is v1.3.14."""
    on = _get("v1.3.15").render(task_references=True, **BASE)
    assert "`data.select`" in on and "/first/name" in on and '"op": "eq", "value": "exited"' in on
    assert "`text.format`" in on and '"template": "github.com: {gh}' in on and "ITS `/text`" in on
    off = _get("v1.3.15").render(task_references=False, **BASE)
    assert "data.select" not in off and "text.format" not in off
    old = _get("v1.3.14").render(task_references=True, **BASE)
    assert "data.select" not in old
    added = [line for line in on.splitlines() if line not in set(old.splitlines())]
    assert len(added) <= 12, added  # the direction is a SHORTER prompt: no long rule text
