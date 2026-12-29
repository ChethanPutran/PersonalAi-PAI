"""The Settings page's layout of the orchestration section covers every setting and names only real ones."""

from collections import Counter

from pai.config.models.orchestration import OrchestratorConfig
from pai.config.models.orchestration_layout import GROUPS, SHOWN_WHEN


def test_every_setting_is_in_exactly_one_group():
    placed = Counter(name for g in GROUPS for name in g.fields)
    assert set(placed) == set(OrchestratorConfig.model_fields) and max(placed.values()) == 1


def test_a_condition_names_a_setting_of_the_same_group_shown_above_and_values_it_can_have():
    for name, (decider, values) in SHOWN_WHEN.items():
        group = next(g for g in GROUPS if name in g.fields)
        assert decider in group.fields and group.fields.index(decider) < group.fields.index(name), name
        for value in values:
            OrchestratorConfig.model_validate({decider: value})
