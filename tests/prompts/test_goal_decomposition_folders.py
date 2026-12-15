"""planning.goal_decomposition v1.3.10 and later: the FOLDERS section (design PAI-PLG-015, 5.5), and nothing else changes."""

from pai.config.models.prompts import PromptRegistryConfig
from pai.prompts.registry import PromptRegistry

BASE = dict(
    goal="what is in my Downloads",
    capabilities_block="- files.list",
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


def test_the_folders_section_is_present_only_with_a_block_and_tells_the_model_to_write_the_word():
    on = _get().render(folders_block="- MobilePhone: downloads = /storage/emulated/0/Download (allowed)", **BASE)
    assert "## FOLDERS (system-verified, trusted)" in on
    assert "<<<BEGIN_FOLDERS>>>" in on and "/storage/emulated/0/Download" in on
    assert "NEVER invent an absolute path" in on and "`root` is never `/`" in on
    assert "on the device that runs the step" in on  # v1.3.17 wording
    for off in (_get().render(**BASE), _get().render(folders_block="", **BASE)):
        assert "FOLDERS" not in off and "BEGIN_FOLDERS" not in off


def test_without_a_block_the_prompt_is_the_previous_version_apart_from_nothing():
    assert _get("v1.3.10").render(**BASE) == _get("v1.3.9").render(**BASE)
