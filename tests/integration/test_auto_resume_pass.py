"""The startup pass that resumes interrupted plans by itself (`TaskOrchestrator._auto_resume_pass`, PAI-ORCH-025 5.3).

Real plan repository, real recovery and resume preparation; the background run itself is captured (`spawn_resume`)."""
import asyncio
from types import SimpleNamespace

import pytest

from pai.planning.models import Plan
from pai.plans.record import plan_row
from pai.storage.repositories.plan import PlanRepository
from pai.storage.repositories.task import TaskRepository
from pai.storage.repositories.task_attempt import TaskAttemptRepository
from rig import rig, spec  # noqa: F401
from test_resume_vs_recovery import session_factory  # noqa: F401


def make_orchestrator(plans, tm, *, irreversible=(), usage_guard=None, max_per_start=5):
    from pai.orchestration.orchestrator import TaskOrchestrator
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.plan_repo, o.task_manager, o.usage_guard, o.push_service = plans, tm, usage_guard, None
    o.auto_resume_interrupted, o.auto_resume_max_age_minutes, o.auto_resume_max_per_start = True, 30, max_per_start
    caps = [SimpleNamespace(id=c, sideEffects="irreversible") for c in irreversible]
    o.plugin_manager = SimpleNamespace(get_catalog=lambda: [SimpleNamespace(id="p")],
                                       get_manifest=lambda pid: SimpleNamespace(capabilities=caps))
    o.started = []
    o.spawn_resume = lambda job, on_done: o.started.append(job)
    return o


async def make_plan(plans, goal_id, *, origin="user_direct", caps=("files.read",), status="interrupted"):
    steps = [spec(f"s{i}", capability=c) for i, c in enumerate(caps)]
    plan = Plan(goal=f"goal {goal_id}", tasks=steps)
    await plans.create(plan_row(plan, goal_id=goal_id, user_id="u", session_id="s", request_id=goal_id, origin=origin))
    await plans.set_status(plan.id, status)
    return plan


async def setup(rig, session_factory):
    plans = PlanRepository(session_factory)
    tm = await rig.make_tm(store_=TaskRepository(session_factory))
    tm.attempt_repo = TaskAttemptRepository(session_factory)
    return plans, tm


@pytest.mark.asyncio
async def test_an_eligible_plan_is_resumed_once_and_claimed(rig, session_factory):
    plans, tm = await setup(rig, session_factory)
    plan = await make_plan(plans, "r1")
    o = make_orchestrator(plans, tm)
    assert await o._auto_resume_pass([plan.id]) == 1
    assert len(o.started) == 1 and o.started[0].row["id"] == plan.id
    assert o.started[0].plan.metadata["auto_resume"] is True and o.started[0].plan.metadata["kind"] == "resume"
    assert (await plans.get(plan.id))["status"] == "superseded"          # claimed: a manual resume now gets 409
    assert await o._auto_resume_pass([plan.id]) == 0                     # and a second pass does not run it again


@pytest.mark.asyncio
async def test_voice_agent_and_unknown_origins_stay_for_the_user(rig, session_factory):
    plans, tm = await setup(rig, session_factory)
    ids = []
    for i, origin in enumerate(["voice", "agent_autonomous", None]):
        ids.append((await make_plan(plans, f"r{i}", origin=origin)).id)
    o = make_orchestrator(plans, tm)
    assert await o._auto_resume_pass(ids) == 0 and not o.started
    for i in ids:
        assert (await plans.get(i))["status"] == "interrupted"


@pytest.mark.asyncio
async def test_a_plan_with_an_irreversible_step_left_stays_for_the_user(rig, session_factory):
    plans, tm = await setup(rig, session_factory)
    plan = await make_plan(plans, "r1", caps=("files.read", "mail.send"))
    o = make_orchestrator(plans, tm, irreversible=["mail.send"])
    assert await o._auto_resume_pass([plan.id]) == 0
    assert (await plans.get(plan.id))["status"] == "interrupted"


@pytest.mark.asyncio
async def test_a_user_over_their_usage_limit_is_not_resumed(rig, session_factory):
    class Over:
        async def check(self, user_id):
            raise RuntimeError("limit")
    plans, tm = await setup(rig, session_factory)
    plan = await make_plan(plans, "r1")
    o = make_orchestrator(plans, tm, usage_guard=Over())
    assert await o._auto_resume_pass([plan.id]) == 0
    assert (await plans.get(plan.id))["status"] == "interrupted"


@pytest.mark.asyncio
async def test_at_most_max_per_start_plans_are_resumed(rig, session_factory):
    plans, tm = await setup(rig, session_factory)
    ids = []
    for i in range(3):
        ids.append((await make_plan(plans, f"r{i}")).id)
    o = make_orchestrator(plans, tm, max_per_start=2)
    assert await o._auto_resume_pass(ids) == 2
    assert (await plans.get(ids[2]))["status"] == "interrupted"


@pytest.mark.asyncio
async def test_interrupt_live_returns_exactly_the_plans_this_restart_interrupted(rig, session_factory):
    plans, _ = await setup(rig, session_factory)
    running = await make_plan(plans, "r1", status="executing")
    done = await make_plan(plans, "r2", status="completed")
    assert await plans.interrupt_live() == [running.id]
    assert (await plans.get(done.id))["status"] == "completed"
    assert await plans.interrupt_live() == []
