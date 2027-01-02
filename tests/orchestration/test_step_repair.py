"""Step repair inside a running plan (PAI-ORCH-039 5.4 and 5.5).

The planner stack, prompts, plan phases and scheduler are the real ones; the model is scripted and the desktop simulated.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

from pai.common.enums.permission import Origin
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.step_repair import RepairLimits
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.models import TASK_CANCELLED, TaskResult
from pai_bus import EventBus, EventBusConfig
from tests.planning.live import explore_world as w
from tests.planning.live import harness

GOAL = "Show me the Flutter version file and then the readme on my desktop"
WRONG = f"{w.SDK}/bin/cache/version.json"
RIGHT = f"{w.SDK}/bin/cache/flutter.version.json"
README = f"{w.SDK}/README.md"
ONE_STAGE = SimpleNamespace(wants_next_stage=lambda *_, **__: False)


class Tasks:
    """Plays ``TaskManager`` over the simulated desktop, under the real scheduler."""

    def __init__(self, world: w.World) -> None:
        self.world, self.store = world, world.store

    async def run(self, spec: Any, context: Any, wait: bool = True) -> TaskResult:
        result = self.world._run(spec, context)
        if task := self.world.tasks.get(result.task_id):
            task.failure_class = getattr(result, "failure_class", None)
        return result


@pytest_asyncio.fixture
async def planner(tmp_path):
    return await harness.build_planner(tmp_path)


def looks(path: str) -> dict[str, Any]:
    return {"looks": [{"tool": "files.list", "args": {"path": path}}]}


def retry(path: str) -> dict[str, Any]:
    return {"retry": {"path": path}, "note": "the file has another name"}


async def run(planner, *replies, world=None, limits=RepairLimits(), origin=Origin.USER_DIRECT, path=WRONG):
    world = world or w.World(asks=False)
    model = w.ScriptedModel(*replies)
    planner.goal_decomposer.llm = model
    o = w.orchestrator(planner, world)
    tasks = Tasks(world)
    bus = EventBus(EventBusConfig())
    o.task_manager, o.dag_scheduler = tasks, DAGScheduler(event_bus=bus, task_manager=tasks)
    o.step_repair_limits, o.explore_limits = limits, None
    o._request_strategy = lambda: ONE_STAGE
    plan = w.plan(
        GOAL, w.step("task_1", "files.read", path=path), w.step("task_2", "files.read", ("task_1",), path=README)
    )
    result = await o._execute_plan_body(plan=plan, task_specs=plan.tasks, context=w.context(GOAL, origin))
    return result, world, model


def paths(world: w.World) -> list[str]:
    return [str(spec.parameters.get("path")) for spec, _ in world.runs]


async def test_the_step_is_corrected_and_what_depends_on_it_goes_on(planner):
    result, world, model = await run(planner, looks(f"{w.SDK}/bin/cache"), retry(RIGHT))
    assert result["status"] == "completed" and result["failed"] == []
    assert paths(world) == [WRONG, f"{w.SDK}/bin/cache", RIGHT, README]
    assert [route for route, _ in model.calls] == ["planner_step_repair"] * 2
    fixed, context = world.runs[2]
    assert fixed.id == "task_1" and fixed.metadata[TAINTED_INPUTS_KEY] and not context.pre_approved
    note = next(r for r in result["results"] if r.get("task_id") == "step_repair")
    assert note["output"]["say_which_values_were_replaced"][0]["changed"]["path"] == {"was": WRONG, "now": RIGHT}


async def test_switched_off_the_step_fails_as_before(planner):
    result, world, model = await run(planner, limits=None)
    assert result["failed"] and paths(world) == [WRONG] and not model.calls


async def test_nothing_unattended_repairs(planner):
    result, _, model = await run(planner, origin=Origin.SCHEDULED)
    assert result["failed"] and not model.calls


@pytest.mark.parametrize("reply", [{"give_up": True}, "no", RuntimeError("down")])
async def test_without_a_usable_answer_the_failure_stands(planner, reply):
    result, world, _ = await run(planner, reply, reply)
    assert "task_1" in result["failed"] and paths(world) == [WRONG]
    assert not any(r.get("task_id") == "step_repair" for r in result["results"])


async def test_the_same_call_is_not_sent_again_and_tries_are_limited(planner):
    wrong = f"{w.SDK}/bin/cache/other.json"
    result, world, _ = await run(planner, retry(WRONG), retry(wrong), limits=RepairLimits(max_tries=1))
    assert result["failed"] and paths(world) == [WRONG, wrong]


async def test_a_refusal_of_the_corrected_call_ends_it(planner):
    world = w.World(asks=False)
    original = world._run

    def deny_the_second(spec: Any, context: Any) -> TaskResult:
        if world.runs:
            world.runs.append((spec, context))
            return TaskResult(task_id="rt-no", success=False, error=TASK_CANCELLED)
        return original(spec, context)

    world._run = deny_the_second
    result, _, model = await run(planner, retry(RIGHT), world=world)
    assert result["failed"] and len(model.calls) == 1
    assert next(r for r in result["results"] if r.get("spec_id") == "task_1")["error"] == TASK_CANCELLED


async def test_a_path_the_user_wrote_is_not_swapped_for_one_nothing_showed(planner):
    invented = f"{w.SDK}/README.md"
    world = w.World(asks=False)
    model_replies = (retry(invented), {"give_up": True})
    plan_goal = f"Read {WRONG}"
    planner.goal_decomposer.llm = w.ScriptedModel(*model_replies)
    o = w.orchestrator(planner, world)
    tasks = Tasks(world)
    o.task_manager, o.dag_scheduler = tasks, DAGScheduler(event_bus=EventBus(EventBusConfig()), task_manager=tasks)
    o.step_repair_limits, o.explore_limits, o._request_strategy = RepairLimits(), None, lambda: ONE_STAGE
    plan = w.plan(plan_goal, w.step("task_1", "files.read", path=WRONG))
    await o._execute_plan_body(plan=plan, task_specs=plan.tasks, context=w.context(plan_goal))
    assert paths(world) == [WRONG]


async def test_a_script_keeps_the_corrected_result_under_the_call_it_wrote(planner):
    """A script written again asks for the ORIGINAL call, and must get what the corrected one returned."""
    kept: list[tuple[Any, TaskResult]] = []
    calls = SimpleNamespace(
        goes_on=False,
        take=lambda spec: None,
        keep=lambda spec, result: kept.append((spec, result)),
        keep_error=lambda spec, error: None,
    )
    tasks = Tasks(w.World(asks=False))

    class Mend:
        async def repair(self, spec: Any, result: Any, context: Any, **_: Any) -> TaskResult:
            return TaskResult(task_id="rt-fixed", success=True, output={"content": "x"})

    scheduler = DAGScheduler(event_bus=EventBus(EventBusConfig()), task_manager=tasks)
    step = w.step("task_1", "files.read", path=WRONG)
    done = await scheduler.execute([step], context=w.context(GOAL), calls=calls, repair=Mend())
    assert done.completed == ["task_1"]
    assert kept[0][0].parameters == {"path": WRONG} and kept[0][1].success
