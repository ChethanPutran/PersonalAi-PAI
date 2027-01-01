"""A skill run on the real outline engine, with a scripted planner and a fake scheduler.

What is checked: the user's steps run in their order, unchanged; a fixed step costs no planner call; a failure stops the
run or, where the step says so, only what needs its result; and a run survives a restart with the steps it started with.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

import pai.orchestration.builtin_plugin_list  # noqa: F401  (registers which built-ins return trusted data)
from pai.common.enums.planning import PlanLanguage
from pai.common.enums.skills import SkillRunStatus, SkillSource
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.models import Plan, TaskSpec
from pai.planning.staging import EXPAND_CONTEXT_KEY
from pai.planning.strategies.hierarchical import HierarchicalLimits, StopReason, drive
from pai.planning.strategies.outline import Outline
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.skills.models import Skill
from pai.skills.run import LAUNCH_RECORD_KEY, SkillLaunch, SkillStrategy, build_launch, skill_limits

CONTEXT = {"user_id": "u1", "session_id": "s1", "request_id": "req-1"}
NOW = datetime(2026, 12, 22, tzinfo=UTC)


def task(capability, params=None):
    return TaskSpec(id="task_1", name=capability, type="one_shot", capability=capability, parameters=params or {})


class Planner:
    """Counts model planning (``create_plan``) apart from fixed steps."""

    plan_language = PlanLanguage.JSON

    def __init__(self, plans=(), refuse=()):
        self.plans, self.refuse = list(plans), set(refuse)
        self.model_calls, self.fixed_calls = [], []

    async def create_outline(self, *a, **k):
        raise AssertionError("the steps are given")

    async def revise_outline(self, *a, **k):
        raise AssertionError("the user's steps are never revised")

    async def create_plan(self, goal, context=None):
        self.model_calls.append((goal, context))
        nxt = self.plans.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return Plan(goal=goal, tasks=nxt, context={})

    async def create_fixed_plan(self, capability, parameters, context, *, title):
        self.fixed_calls.append((capability, parameters, context.get("prior_tasks")))
        if capability in self.refuse:
            raise ValueError(f"{capability} is not available right now")
        return Plan(goal=title, tasks=[task(capability, parameters)], context={})

    def chat_only_plan(self, goal, context=None):
        return Plan(goal=goal, tasks=[task("chat.reply")], context={})

    async def output_shapes(self, user_id):
        return {}


class Runner:
    def __init__(self, fail=None):
        self.fail, self.ran = fail or {}, []

    async def __call__(self, plan, stage):
        out = []
        for t in plan.tasks:
            self.ran.append(t)
            base = {"task_id": f"rt:{t.id}", "spec_id": t.id, "capability": t.capability}
            if t.capability in self.fail:
                failure_class, error = self.fail[t.capability]
                out.append(
                    {**base, "success": False, "status": "failed", "error": error, "failure_class": failure_class}
                )
            else:
                out.append({**base, "success": True, "status": "completed", "output": {"text": t.capability}})
        return {"results": out}

    @property
    def capabilities(self):
        return [t.capability for t in self.ran]


def skill(*steps, **fields) -> Skill:
    return Skill.model_validate(
        {"id": "k1", "slug": "demo", "name": "Demo", "source": SkillSource.USER, "steps": list(steps), **fields}
    )


def fixed(step_id, capability, **fields):
    return {"id": step_id, "do": capability, **fields}


def start(item: Skill, planner, values=None) -> tuple[SkillStrategy, object]:
    launch = build_launch(item, values or {}, run_id="run-1", now=NOW)
    strategy = SkillStrategy(launch, skill_limits(launch, HierarchicalLimits()))
    return strategy, strategy.new_run(planner, "", dict(CONTEXT))


def execute(item, planner, runner, values=None):
    _strategy, run = start(item, planner, values)
    asyncio.run(drive(run, runner))
    return run


def statuses(run):
    return [s.status.value for s in run.outline.steps]


def test_fixed_steps_run_in_order_without_one_planner_call():
    planner, runner = Planner(), Runner()
    run = execute(skill(fixed("a", "x.one"), fixed("b", "x.two"), fixed("c", "x.three")), planner, runner)
    assert runner.capabilities == ["x.one", "x.two", "x.three"] and run.wave == 3
    assert planner.model_calls == [] and run.planner_calls == 0
    assert run.stop is StopReason.COMPLETED and run.carried()["failed"] == []


def test_a_worded_step_is_planned_with_its_own_words_and_the_guidance_only():
    planner, runner = Planner(plans=[[task("notes.create")]]), Runner()
    item = skill(
        fixed("a", "x.one"),
        {"id": "b", "say": "Save it for {{ who }}"},
        {"id": "c", "do": "x.three", "say": "Clean up on my laptop"},
        body="Keep it short.",
        parameters=[{"name": "who"}],
    )
    run = execute(item, planner, runner, {"who": "dana"})
    assert runner.capabilities == ["x.one", "notes.create", "x.three"] and run.planner_calls == 1
    goal, context = planner.model_calls[0]
    assert context[EXPAND_CONTEXT_KEY] == "Save it for dana"
    assert goal.startswith("Save it for dana") and "Keep it short." in goal
    assert "laptop" not in goal, "another step's device must not steer this one"


def test_steps_without_an_order_run_side_by_side():
    runner = Runner()
    run = execute(skill(fixed("a", "x.one", after=[]), fixed("b", "x.two", after=[])), Planner(), runner)
    assert run.wave == 1 and runner.capabilities == ["x.one", "x.two"]


def test_a_reference_reads_the_named_step():
    planner = Planner()
    item = skill(
        fixed("a", "x.one"),
        fixed("b", "x.two"),
        fixed("c", "x.three", **{"with": {"text": {"$ref": {"task": "a", "path": "/text"}}}}),
    )
    execute(item, planner, Runner())
    capability, parameters, prior = planner.fixed_calls[2]
    assert (capability, parameters) == ("x.three", {"text": {"$ref": {"task": "s1_task_1", "path": "/text"}}})
    assert prior["s1_task_1"] == "x.one"


@pytest.mark.parametrize(
    "failure", [("permission_denied", "declined"), ("timeout", "too slow"), ("invalid_input", "x")]
)
def test_a_failed_fixed_step_stops_the_run_and_is_never_tried_again(failure):
    planner, runner = Planner(), Runner(fail={"x.two": failure})
    run = execute(skill(fixed("a", "x.one"), fixed("b", "x.two"), fixed("c", "x.three")), planner, runner)
    assert runner.capabilities == ["x.one", "x.two"]
    assert statuses(run) == ["done", "failed", "skipped"] and run.stop is StopReason.STEP_FAILED
    assert run.carried()["failed"]


def test_continue_skips_only_the_steps_that_read_the_failed_one():
    item = skill(
        fixed("a", "x.one", on_failure="continue"),
        fixed("b", "x.two", **{"with": {"text": {"$ref": {"task": "a"}}}}),
        fixed("c", "x.three"),
    )
    runner = Runner(fail={"x.one": ("permission_denied", "declined")})
    run = execute(item, Planner(), runner)
    assert runner.capabilities == ["x.one", "x.three"] and statuses(run) == ["failed", "skipped", "done"]
    assert run.carried()["failed"], "a run with a failed step is not reported as a full success"


def test_a_step_that_cannot_be_called_is_a_failed_step():
    item = skill(fixed("a", "x.gone", on_failure="continue"), fixed("b", "x.two"))
    runner = Runner()
    run = execute(item, Planner(refuse={"x.gone"}), runner)
    assert runner.capabilities == ["x.two"] and statuses(run) == ["failed", "done"]

    stopped = execute(skill(fixed("a", "x.gone"), fixed("b", "x.two")), Planner(refuse={"x.gone"}), Runner())
    assert statuses(stopped) == ["failed", "skipped"] and stopped.stop is StopReason.EXPANSION_FAILED


def test_a_worded_step_after_untrusted_data_is_tainted():
    planner, runner = Planner(plans=[[task("notes.create")]]), Runner()
    execute(skill(fixed("a", "web.search"), {"id": "b", "say": "Save it"}), planner, runner)
    assert runner.ran[1].metadata[TAINTED_INPUTS_KEY]


def test_an_interrupted_run_goes_on_with_the_steps_it_started_with():
    planner = Planner()
    _strategy, run = start(skill(fixed("a", "x.one"), fixed("b", "x.two")), planner)
    first = asyncio.run(run.start())
    record = first.metadata

    launch = SkillLaunch.model_validate(record[LAUNCH_RECORD_KEY])
    again = SkillStrategy(launch, HierarchicalLimits()).restore_run(
        planner,
        launch.goal,
        dict(CONTEXT),
        record,
        outline=Outline.model_validate(record["outline"]),
        wave_specs=first.tasks,
        results=[],
    )
    runner = Runner()

    async def finish():
        plan = await again.advance(await runner(first, 1))
        assert [t.capability for t in plan.tasks] == ["x.two"]
        assert await again.advance(await runner(plan, 2)) is None

    asyncio.run(finish())
    assert statuses(again) == ["done", "done"] and planner.model_calls == []


def test_a_resume_that_finds_no_steps_is_recorded_as_failed_and_handed_back():
    """The outline record can be unusable after a restart: the run is closed, and the caller goes on without it."""

    class Skills:
        ended: list[SkillRunStatus] = []

        async def finish(self, user_id, launch, status):
            self.ended.append(status)

    class Host:
        skills = Skills()

    class Strategy:
        launch = None

    async def nothing():
        return None

    async def go():
        return await TaskOrchestrator._following_skill(Host(), "u1", Strategy(), nothing())

    assert asyncio.run(go()) is None
    assert Host.skills.ended == [SkillRunStatus.FAILED]
