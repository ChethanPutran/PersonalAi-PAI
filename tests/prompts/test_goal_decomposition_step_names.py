"""planning.goal_decomposition v1.3.20 (PAI-FE-014): step names are what the chat's activity feed shows while a step
runs, so the prompt asks for an action ("Finding the newest download") and every example name is written that way."""

import re

from pai.prompts.registry import PromptRegistry, PromptRegistryConfig

EXAMPLE_NAME = re.compile(r'"name": "([^"]+)"')


def _template(version: str) -> str:
    registry = PromptRegistry(PromptRegistryConfig(root="prompts", frozen=True))
    return registry.get("planning.goal_decomposition", version=version).source


def test_the_prompt_asks_for_an_action_the_user_can_read():
    assert '"name" is shown while the step runs' in _template("v1.3.20")


def test_every_example_name_starts_with_an_ing_verb():
    names = EXAMPLE_NAME.findall(_template("v1.3.20"))
    assert len(names) == 8
    assert all(n.split()[0].endswith("ing") for n in names), names


def _without_names(source: str) -> str:
    return EXAMPLE_NAME.sub('"name": ""', re.sub(r'"name" is [^\n]*', "", source))


def test_only_the_names_changed_from_v1_3_19():
    assert _without_names(_template("v1.3.19")) == _without_names(_template("v1.3.20"))
