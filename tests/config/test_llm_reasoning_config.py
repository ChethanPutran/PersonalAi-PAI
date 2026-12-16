"""`llm_reasoning`: a typed per-role level (none/minimal/low/medium/high), validated, backward compatible with the old
dict shape, with planner on and chat off in the shipped config.yaml (PAI-LLM-010)."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from pai.common.enums.llm import ReasoningEffort
from pai.config.models.llm import LLMReasoningConfig
from pai.config.reload import LIVE_GROUPS

CONFIG_YAML = Path(__file__).resolve().parents[2] / "config" / "config.yaml"


def test_the_old_dict_shape_still_loads_and_maps_back():
    cfg = LLMReasoningConfig.model_validate({"planner": "none", "chat": "none", "agent": "high"})
    assert cfg.planner is ReasoningEffort.NONE
    assert cfg.as_map() == {"planner": "none", "chat": "none", "agent": "high"}


def test_roles_left_empty_are_not_in_the_map():
    assert LLMReasoningConfig().as_map() == {}
    assert LLMReasoningConfig(planner="low").as_map() == {"planner": "low"}


def test_an_unknown_level_is_an_error_naming_the_allowed_values():
    with pytest.raises(ValidationError, match="minimal"):
        LLMReasoningConfig.model_validate({"planner": "extreme"})
    with pytest.raises(ValidationError):
        LLMReasoningConfig.model_validate({"my_custom_route": "extreme"})


def test_any_route_of_the_catalogue_takes_a_level_and_a_route_outside_it_is_refused():
    assert LLMReasoningConfig.model_validate({"planner_outline": "low"}).as_map() == {"planner_outline": "low"}
    with pytest.raises(ValidationError, match="no such route"):  # a typo is an error, not an ignored setting
        LLMReasoningConfig.model_validate({"summary": "low"})


def test_the_shipped_config_thinks_for_planning_and_not_for_chat():
    shipped = LLMReasoningConfig.model_validate(yaml.safe_load(CONFIG_YAML.read_text())["llm_reasoning"])
    assert shipped.planner is ReasoningEffort.LOW
    assert shipped.chat is ReasoningEffort.NONE


def test_the_settings_schema_offers_the_levels_as_a_dropdown_with_help():
    schema = LLMReasoningConfig.model_json_schema()
    assert set(schema["$defs"]["ReasoningEffort"]["enum"]) == {"none", "minimal", "low", "medium", "high"}
    assert "none = off" in schema["properties"]["planner"]["description"]


def test_reasoning_is_in_the_live_reload_group():
    assert "llm_reasoning" in LIVE_GROUPS["llm"]
