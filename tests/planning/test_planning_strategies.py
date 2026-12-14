"""Planning strategies (PAI-ORCH-031 phase 1): the registry, the config alias and gate, the live swap, and that
`single_shot` / `staged` are the same behaviour as before (no model)."""

import asyncio
from types import SimpleNamespace

import pytest
from loguru import logger
from pydantic import ValidationError

import pai.orchestration.builtin_plugin_list  # noqa: F401
from pai.common.enums.planning import IMPLEMENTED_PLANNING_STRATEGIES, PlanningStrategyName, StrategyChosenBy
from pai.config.app import Config
from pai.config.models.orchestration import OrchestratorConfig
from pai.config.reload import LIVE_GROUPS, _group_of, _reload_planning
from pai.orchestration import orchestrator as orch_module
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.models import Plan, TaskSpec
from pai.planning.staging import CONTINUE_CAPABILITY_ID, should_continue
from pai.planning.strategies import STRATEGY_OVERRIDE_KEY, SingleShotStrategy, StagedStrategy, build_registry

DONE = {"status": "completed", "failed": [], "results": []}
SINGLE, STAGED = PlanningStrategyName.SINGLE_SHOT, PlanningStrategyName.STAGED
HIER = PlanningStrategyName.HIERARCHICAL


def spec(i, cap, **kw):
    return TaskSpec(id=i, capability=cap, parameters={}, **kw)


def registry(**fields):
    return build_registry(OrchestratorConfig(**fields))


class RecordingPlanner:
    def __init__(self):
        self.calls = []

    async def create_plan(self, goal, context=None):
        self.calls.append((goal, context))
        return Plan(id="p1", goal=goal, tasks=[spec("a", "chat.reply")])


# ---------------------------------------------------------------- the strategies


def test_the_default_is_single_shot_and_never_asks_for_a_second_stage():
    reg = registry()
    strategy, choice = reg.choose()
    assert strategy.name is SINGLE and not strategy.offers_continue
    assert (choice.strategy, choice.chosen_by) == (SINGLE, StrategyChosenBy.CONFIG)
    tasks = [spec("a", "files.list"), spec("b", CONTINUE_CAPABILITY_ID, depends_on=["a"])]
    assert strategy.wants_next_stage(tasks, DONE, stage=1) is False


@pytest.mark.parametrize("stage", [1, 2, 3])
@pytest.mark.parametrize("max_stages", [2, 3, 4])
@pytest.mark.parametrize("with_marker", [True, False])
@pytest.mark.parametrize("status", ["completed", "failed"])
def test_staged_answers_exactly_like_should_continue(stage, max_stages, with_marker, status):
    """The equivalence the move is built on: StagedStrategy delegates to the old function."""
    tasks = [spec("a", "files.list")] + ([spec("b", CONTINUE_CAPABILITY_ID, depends_on=["a"])] if with_marker else [])
    result = {**DONE, "status": status, "failed": ["a"] if status == "failed" else []}
    strategy = StagedStrategy(max_stages=max_stages)
    assert strategy.wants_next_stage(tasks, result, stage=stage) == should_continue(
        tasks, result, stage=stage, max_stages=max_stages
    )


@pytest.mark.parametrize("strategy", [SingleShotStrategy(), StagedStrategy(max_stages=2)])
def test_the_first_plan_is_one_unchanged_planner_call(strategy):
    planner, context = RecordingPlanner(), {"user_id": "u1"}
    plan = asyncio.run(strategy.plan_first(planner, "do it", context))
    assert plan.id == "p1" and planner.calls == [("do it", context)]


# ---------------------------------------------------------------- configuration


def test_the_staged_planning_alias_selects_staged_and_logs_one_deprecation_line():
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    try:
        reg = registry(staged_planning=True)
    finally:
        logger.remove(sink)
    strategy, choice = reg.choose()
    assert strategy.name is STAGED and strategy.offers_continue
    assert choice.reason == "staged_planning alias"
    assert sum("staged_planning is deprecated" in line for line in lines) == 1


def test_an_explicit_strategy_needs_no_alias_and_the_alias_does_not_override_it():
    assert registry(planning_strategy="staged").choose()[0].name is STAGED
    cfg = OrchestratorConfig(planning_strategy="staged", staged_planning=True)
    assert not cfg.uses_staged_planning_alias() and cfg.effective_planning_strategy() is STAGED
    assert OrchestratorConfig().effective_planning_strategy() is SINGLE


def test_staged_stage_budget_comes_from_the_config():
    assert registry(planning_strategy="staged", staged_planning_max_stages=4).choose()[0].max_stages == 4


@pytest.mark.parametrize("name", ["auto"])  # `hierarchical` was unbuilt until phase 3
def test_an_unbuilt_strategy_is_refused_by_the_config_not_silently_replaced(name):
    with pytest.raises(ValidationError, match="not implemented yet"):
        OrchestratorConfig(planning_strategy=name)
    assert {PlanningStrategyName(name)}.isdisjoint(IMPLEMENTED_PLANNING_STRATEGIES)


def test_an_unknown_strategy_name_is_refused():
    with pytest.raises(ValidationError):
        OrchestratorConfig(planning_strategy="fastest")


def test_a_default_that_slipped_past_the_validator_falls_back_to_single_shot_with_a_warning():
    lines = []
    sink = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    try:
        reg = build_registry(
            OrchestratorConfig.model_construct(
                planning_strategy="auto", staged_planning=False, staged_planning_max_stages=2
            )
        )
    finally:
        logger.remove(sink)
    strategy, choice = reg.choose()
    assert strategy.name is SINGLE and "not implemented" in choice.reason
    assert any("not implemented yet" in line for line in lines)


def test_the_settings_editor_schema_offers_the_strategies_as_an_enum():
    schema = Config.model_json_schema()
    orch = schema["$defs"]["OrchestratorConfig"]["properties"]["planning_strategy"]
    enum_name = orch["$ref"].rsplit("/", 1)[-1] if "$ref" in orch else orch["allOf"][0]["$ref"].rsplit("/", 1)[-1]
    assert schema["$defs"][enum_name]["enum"] == [s.value for s in PlanningStrategyName]


def test_pai_validate_config_accepts_the_key_and_refuses_an_unbuilt_value(tmp_path):
    from pai.config.strict import validate_files

    ok, bad = tmp_path / "ok.yaml", tmp_path / "bad.yaml"
    ok.write_text("orchestration:\n  planning_strategy: staged\n")
    bad.write_text("orchestration:\n  planning_strategy: auto\n")
    assert validate_files([ok]) == 0
    assert validate_files([bad]) != 0


def test_the_shipped_config_files_accept_the_key():
    from pai.config import settings_admin as S

    assert S.validate_settings(Config, {"orchestration": {"planning_strategy": "staged"}}, {}) == []
    assert S.validate_settings(Config, {"orchestration": {"planning_strategy": "auto"}}, {})  # refused


# ---------------------------------------------------------------- the per-request override


@pytest.mark.parametrize(
    ("override", "allowed", "expected", "chosen_by"),
    [
        (None, True, SINGLE, StrategyChosenBy.CONFIG),
        ("staged", True, STAGED, StrategyChosenBy.OVERRIDE),
        ("staged", False, SINGLE, StrategyChosenBy.CONFIG),  # not allowed: ignored
        ("nonsense", True, SINGLE, StrategyChosenBy.CONFIG),  # not a name: ignored
        ("hierarchical", True, HIER, StrategyChosenBy.OVERRIDE),  # built in phase 3
        ("auto", True, SINGLE, StrategyChosenBy.OVERRIDE),  # named, not built: single_shot, says so
    ],
)
def test_the_registry_honours_an_override_only_when_allowed_and_valid(override, allowed, expected, chosen_by):
    strategy, choice = registry().choose(override, override_allowed=allowed)
    assert strategy.name is expected and choice.chosen_by is chosen_by


def make_orchestrator(*, dev_tools, admin, config=None):
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.strategies = build_registry(config or OrchestratorConfig())
    o.dev_tools_enabled = lambda: dev_tools

    async def is_admin(user_id):
        return admin and user_id == "root"

    o.is_admin_user = is_admin
    return o


@pytest.mark.parametrize(
    ("dev_tools", "user", "expected"),
    [
        (True, "root", STAGED),  # dev tools + development + admin: honoured
        (False, "root", SINGLE),  # dev tools off or not a development server
        (True, "someone", SINGLE),  # not an admin
    ],
)
def test_the_orchestrator_gates_the_override_on_dev_tools_and_an_admin_caller(dev_tools, user, expected):
    o = make_orchestrator(dev_tools=dev_tools, admin=True)
    strategy, _ = asyncio.run(orch_module._choose_strategy(o, user, {STRATEGY_OVERRIDE_KEY: "staged"}))
    assert strategy.name is expected


def test_without_the_admin_hook_nobody_can_override():
    o = make_orchestrator(dev_tools=True, admin=True)
    o.is_admin_user = None
    strategy, choice = asyncio.run(orch_module._choose_strategy(o, "root", {STRATEGY_OVERRIDE_KEY: "staged"}))
    assert strategy.name is SINGLE and choice.chosen_by is StrategyChosenBy.CONFIG


def test_the_chat_route_cannot_carry_an_override():
    """/chat builds the planning context from fixed fields: a client has no way to name a strategy."""
    import inspect

    from pai.api.routes import chat

    assert STRATEGY_OVERRIDE_KEY not in inspect.getsource(chat)


# ---------------------------------------------------------------- the live swap


def test_planning_is_a_live_settings_group():
    assert "planning" in LIVE_GROUPS
    for path in ("orchestration.planning_strategy", "orchestration.staged_planning"):
        assert _group_of(path) == "planning"


def test_a_reload_swaps_the_registry_in_one_step_and_a_running_request_keeps_its_strategy():
    o = make_orchestrator(dev_tools=False, admin=False)
    o.planner = SimpleNamespace(goal_decomposer=SimpleNamespace(staged_planning=False))
    o.staged_planning, o.staged_max_stages = False, 2
    before = o.strategies
    seen = {}

    async def request():
        token = orch_module._REQUEST_STRATEGY.set(await orch_module._choose_strategy(o, "u", None))
        try:
            seen["start"] = o._request_strategy().name
            swapped.set()
            await resumed.wait()
            seen["end"] = o._request_strategy().name
        finally:
            orch_module._REQUEST_STRATEGY.reset(token)

    async def reload():
        await swapped.wait()
        config = Config(orchestration={"planning_strategy": "staged", "staged_planning_max_stages": 3})
        detail = _reload_planning(SimpleNamespace(orchestrator=o), config)
        resumed.set()
        return detail

    async def main():
        global swapped, resumed
        swapped, resumed = asyncio.Event(), asyncio.Event()
        _, detail = await asyncio.gather(request(), reload())
        return detail

    detail = asyncio.run(main())
    assert detail == "planning strategy: staged"
    assert (seen["start"], seen["end"]) == (SINGLE, SINGLE)  # the request that was running did not change
    assert o.strategies is not before and o._request_strategy().name is STAGED  # the next request does
    assert o._request_strategy().max_stages == 3
    assert o.planner.goal_decomposer.staged_planning is True and o.staged_planning is True


def test_a_request_reads_its_strategy_from_run_and_nothing_leaks_after_it(monkeypatch):
    o = make_orchestrator(dev_tools=False, admin=False, config=OrchestratorConfig(planning_strategy="staged"))
    seen = []

    async def fake_run(**kwargs):
        seen.append(o._request_strategy().name)
        return {"status": "completed"}

    o._run = fake_run
    o.busy_session_policy = "allow"
    asyncio.run(o.run(user_id="u1", goal="hi"))
    assert seen == [STAGED] and orch_module._REQUEST_STRATEGY.get() is None
    assert o._request_strategy().name is STAGED  # outside a request: the live default
