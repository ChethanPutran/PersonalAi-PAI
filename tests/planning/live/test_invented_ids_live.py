"""Invented capability ids on long plans (ISS-0313), with a real model.

With ``orchestrator.constrain_capability_ids`` on, the planner's answer can only name ids it was shown, so no plan may be
rejected for an unknown id. Run on purpose: ``-m live_llm``. The unconstrained rate is a measurement, not an assertion
(a model is stochastic); see design_docs/01_orchestration/dag_planner/invented_capability_ids.md.
"""

import pytest
import pytest_asyncio

import pai.planning.goal_decomposer as gd
from tests.planning.live import fleet, harness
from tests.planning.live.long_plan_goals import LONG_GOALS

pytestmark = pytest.mark.live_llm

UNKNOWN_ID = "which is not available for this user"
SAMPLE = LONG_GOALS[:6]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def planner(tmp_path_factory):
    planner = await fleet.build_fleet_planner(tmp_path_factory.mktemp("invented_ids"))
    planner.goal_decomposer.constrain_capability_ids = True
    return planner


@pytest.mark.parametrize("requester,goal", SAMPLE, ids=[f"goal{i}" for i in range(len(SAMPLE))])
async def test_a_constrained_plan_never_names_an_unknown_capability(planner, monkeypatch, requester, goal):
    rejections: list[str] = []
    original = gd.GoalDecomposer._normalize_tasks

    def counting(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        except ValueError as exc:
            if UNKNOWN_ID in str(exc):
                rejections.append(str(exc)[:200])
            raise

    monkeypatch.setattr(gd.GoalDecomposer, "_normalize_tasks", staticmethod(counting))
    context = {
        "user_id": harness.USER_ID,
        "session_id": f"invented-{abs(hash(goal))}",
        "source_device_id": fleet.BY_KEY[requester],
        "timezone": "Asia/Kolkata",
    }
    try:
        await planner.create_plan(goal, context)
    except Exception as exc:  # another planner defect is not this test's business
        assert UNKNOWN_ID not in str(exc)
    assert rejections == []
