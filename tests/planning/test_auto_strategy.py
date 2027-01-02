"""``planning_strategy: auto`` (PAI-ORCH-031 4.4): which strategy a goal gets, and that the whole request keeps it."""

import asyncio
from types import SimpleNamespace

import pytest

from pai.common.enums.planning import PlanLanguage, PlanningStrategyName, StrategyChosenBy
from pai.config.models.orchestration import OrchestratorConfig
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.orchestration.request_strategy import REQUEST_STRATEGY, choose_strategy, settle_strategy
from pai.planning.models import Plan
from pai.planning.staging import OFFER_CONTINUE_CONTEXT_KEY
from pai.planning.strategies import AutoReason, AutoStrategy, build_registry

SINGLE, STAGED = PlanningStrategyName.SINGLE_SHOT, PlanningStrategyName.STAGED


def auto(**config) -> AutoStrategy:
    strategy = build_registry(OrchestratorConfig(planning_strategy="auto", **config)).choose()[0]
    assert isinstance(strategy, AutoStrategy)
    return strategy


@pytest.mark.parametrize(
    "goal",
    [
        "Find the newest PDF in my Downloads folder and tell me its SHA-256",
        "Show the last 30 log lines of the container using the most memory",
        "Read todo.txt on my server. It names a log file; show me its last lines",
        "Look up Priya in my contacts and send her number to my laptop",
        "Restart whichever service has failed",
        "Check the disk and, if it is over 80% full, delete the old logs",
        "Open the page listed in links.txt",
        "Get the logs of the crashed container",
    ],
)
def test_a_goal_whose_later_step_depends_on_a_result_is_staged(goal):
    strategy, choice = auto().pick(goal)
    assert strategy.name is STAGED and strategy.offers_continue
    assert choice.chosen_by is StrategyChosenBy.AUTO and choice.reason == AutoReason.PICKS_FROM_RESULTS


@pytest.mark.parametrize(
    "goal",
    [
        "Take a photo",
        "What is my location?",
        "Remind me in 10 minutes to stretch",
        "Take a photo with my phone and send it to my laptop",
        "Copy a.pdf, b.pdf and c.pdf from my laptop to my phone",
        "Summarize the last 100 lines of the nginx container's logs",
        "",
    ],
)
def test_a_goal_that_can_be_planned_up_front_takes_one_shot(goal):
    strategy, choice = auto().pick(goal)
    assert strategy.name is SINGLE and choice.reason == AutoReason.KNOWN_UP_FRONT


def test_it_uses_the_configured_stage_budget():
    assert auto(staged_planning_max_stages=4).pick("Open the newest file")[0].max_stages == 4


def _orchestrator(language=PlanLanguage.JSON):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.strategies = build_registry(OrchestratorConfig(planning_strategy="auto"))
    o.busy_session_policy = "allow"
    o.planner = SimpleNamespace(plan_language=language)
    return o


@pytest.mark.parametrize(
    ("goal", "language", "expected"),
    [
        ("Open the newest file", PlanLanguage.JSON, STAGED),
        ("Take a photo", PlanLanguage.JSON, SINGLE),
        ("Take a photo", PlanLanguage.SCRIPT, STAGED),
    ],
)
def test_the_request_is_pinned_to_the_pick_and_the_planner_is_told(goal, language, expected):
    o, seen = _orchestrator(language), {}

    async def fake_run(**kwargs):
        context = ExecutionContext(user_id="u1", session_id="s1")
        strategy, planning_context = await o._planning_inputs(context, {}, None, kwargs["goal"])
        seen.update(first=strategy.name, later=o._request_strategy().name, choice=REQUEST_STRATEGY.get()[1])
        seen["offered"] = planning_context[OFFER_CONTINUE_CONTEXT_KEY]
        return {"status": "completed"}

    o._run = fake_run
    asyncio.run(o.run(user_id="u1", goal=goal))
    assert seen["first"] is expected and seen["later"] is expected  # stages and replans of the request see the same
    assert seen["choice"].chosen_by is StrategyChosenBy.AUTO and seen["offered"] is (expected is STAGED)


def test_a_script_may_always_look_first():
    strategy, choice = auto().pick("Take a photo", scripts=True)
    assert strategy.name is STAGED and choice.reason == AutoReason.SCRIPT_MAY_LOOK
    assert auto().pick("Open the newest file", scripts=True)[1].reason == AutoReason.PICKS_FROM_RESULTS


def test_a_configured_strategy_is_never_changed_by_the_goal():
    o = _orchestrator()
    o.strategies = build_registry(OrchestratorConfig(planning_strategy=SINGLE))
    strategy, _ = asyncio.run(choose_strategy(o, "u1", {}))
    assert settle_strategy(strategy, "Open the newest file") is strategy and REQUEST_STRATEGY.get() is None


def test_used_directly_it_plans_with_its_pick():
    calls = []

    class Planner:
        async def create_plan(self, goal, context=None):
            calls.append(goal)
            return Plan(id="p", goal=goal, tasks=[])

    assert asyncio.run(auto().plan_first(Planner(), "Take a photo", {})).id == "p" and calls == ["Take a photo"]
