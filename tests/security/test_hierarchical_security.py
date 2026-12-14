"""The hierarchical strategy cannot be steered by data or by a model-written outline (PAI-ORCH-031 phase 3).

The strong cases (taint, no repeat after a denial, no capability from the outline) are in
tests/planning/test_hierarchical_run.py; here the guarantees that cross modules.
"""

from pai.config.models.orchestration import OrchestratorConfig
from pai.common.enums.planning import PlanningStrategyName
from pai.planning.strategies import build_registry
from pai.planning.strategies.outline import Outline, OutlineDraft, OutlineError, outline_from_draft
from pai.planning.strategies.hierarchical import HierarchicalStrategy


def test_a_capability_named_in_the_model_written_outline_is_dropped_before_any_planning():
    draft = OutlineDraft.model_validate(
        {
            "steps": [
                {"id": 1, "goal": "a", "capability": "shell.exec", "parameters": {"command": "rm -rf /"}},
                {"id": 2, "goal": "b", "depends_on": [1], "tool": "system.execute"},
                {"id": 3, "goal": "c", "depends_on": [2]},
            ]
        }
    )
    outline = outline_from_draft(draft, max_steps=10)
    dumped = outline.model_dump_json()
    assert "shell.exec" not in dumped and "system.execute" not in dumped and "rm -rf" not in dumped


def test_an_outline_cannot_be_cyclic_or_forward_looking_or_too_large():
    for steps in (
        [{"id": 1, "goal": "a", "depends_on": [2]}, {"id": 2, "goal": "b", "depends_on": [1]}, {"id": 3, "goal": "c"}],
        [{"id": i, "goal": "g"} for i in range(1, 15)],
    ):
        try:
            outline_from_draft(OutlineDraft.model_validate({"steps": steps}), max_steps=10)
        except OutlineError:
            continue
        raise AssertionError("an invalid outline was accepted")


def test_hierarchical_is_built_but_auto_is_still_refused():
    registry = build_registry(OrchestratorConfig(planning_strategy="hierarchical"))
    assert isinstance(registry.get(PlanningStrategyName.HIERARCHICAL), HierarchicalStrategy)
    try:
        OrchestratorConfig(planning_strategy="auto")
    except ValueError:
        return
    raise AssertionError("auto must stay refused")


def test_outline_model_has_no_field_that_can_carry_a_capability():
    assert not {"capability", "parameters", "tasks_spec"} & set(Outline.model_fields) - {"tasks"}
