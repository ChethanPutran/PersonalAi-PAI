"""The Settings page's layout of the orchestration section covers every setting and names only real ones."""

from collections import Counter

from pai.config.app import Config
from pai.config.models.orchestration import OrchestratorConfig
from pai.config.models.orchestration_layout import GROUPS, SHOWN_WHEN, is_borrowed
from pai.config.settings_admin import known_paths


def _own() -> list[str]:
    return [name for g in GROUPS for name in g.fields if not is_borrowed(name)]


def test_every_setting_is_in_exactly_one_group():
    assert sorted(_own()) == sorted(OrchestratorConfig.model_fields)
    placed = Counter(name for g in GROUPS for name in g.fields)
    assert max(placed.values()) == 1


def test_the_config_class_lists_its_settings_in_the_order_of_the_page():
    """One order to learn: settings about the same thing stand together in the code too."""
    assert list(OrchestratorConfig.model_fields) == _own()


def test_borrowed_settings_and_links_exist():
    schema = Config.model_json_schema()
    known = known_paths(schema)
    borrowed = [name for g in GROUPS for name in g.fields if is_borrowed(name)]
    assert borrowed and all(name in known and not name.startswith("orchestration.") for name in borrowed)
    assert all(link.section in schema["properties"] for g in GROUPS for link in g.links)


def test_everything_about_choosing_tools_is_in_one_group():
    group = next(g for g in GROUPS if g.label == "Capability retrieval")
    about = {n for n in OrchestratorConfig.model_fields if n.startswith(("capability_", "tool_search_"))}
    assert set(group.fields) == about | {"compact_tool_text", "llm_reasoning.planner_capability_select"}
    assert [link.section for link in group.links] == ["llm_routes"]


def test_a_condition_names_a_setting_of_the_same_group_shown_above_and_values_it_can_have():
    for name, (decider, values) in SHOWN_WHEN.items():
        group = next(g for g in GROUPS if name in g.fields)
        assert decider in group.fields and group.fields.index(decider) < group.fields.index(name), name
        for value in values:
            OrchestratorConfig.model_validate({decider: value})
