"""The plan view shows what a capability's manifest declares about asking, without pretending to be the gate (ISS-0207)."""

from pai.observability.views import task_spec_view
from pai.planning.goal_decomposer import GoalDecomposer

OBJ = {"type": "object", "properties": {"path": {"type": "string"}}, "required": []}


def caps():
    return {
        "files.delete": {
            "description": "d",
            "parameters": OBJ,
            "requires_confirmation": True,
            "targets": [{"device_id": "dev", "plugin_id": "p", "executor_id": "device_executor"}],
        },
        "files.stat": {
            "description": "s",
            "parameters": OBJ,
            "requires_confirmation": False,
            "targets": [{"device_id": "dev", "plugin_id": "p", "executor_id": "device_executor"}],
        },
    }


def test_a_capability_that_asks_per_its_manifest_is_marked_but_the_seed_stays_false():
    tasks = GoalDecomposer._normalize_tasks(
        [
            {"id": "a", "capability": "files.delete", "parameters": {"path": "/x"}},
            {"id": "b", "capability": "files.stat", "parameters": {"path": "/x"}},
        ],
        caps(),
    )
    asks, quiet = (task_spec_view(t) for t in tasks)
    assert asks["manifest_asks"] is True and quiet["manifest_asks"] is None
    assert asks["requires_confirmation"] is False and tasks[0].requires_confirmation is False  # never the gate
