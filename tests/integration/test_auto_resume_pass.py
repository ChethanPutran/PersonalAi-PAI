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


def make_orchestrator(plans, tm, *, irreversible=(), usage_guard=None, max_per_start=5, builtins=None, enabled=()):
    from pai.orchestration.orchestrator import TaskOrchestrator
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.plan_repo, o.task_manager, o.usage_guard, o.push_service = plans, tm, usage_guard, None
    o.auto_resume_interrupted, o.auto_resume_max_age_minutes, o.auto_resume_max_per_start = True, 30, max_per_start
    caps = [SimpleNamespace(id=c, sideEffects="irreversible") for c in irreversible]
    caps += [SimpleNamespace(id=c, sideEffects="none") for c in ("files.read", "files.write") if c not in irreversible]
    reg = SimpleNamespace(list_all=lambda: [c for c in (builtins or [])],
                          describe_with_schema=lambda: {c.id: {"requires_user_enable": c.requires_user_enable,
                                                               "targets": [{"plugin_id": c.plugin_id}]}
                                                        for c in (builtins or [])})

    async def user_enabled(uid):
        return set(enabled)
    o.capability_router = SimpleNamespace(builtin_registry=reg, _user_enabled_plugin_ids=user_enabled)
    o.audited = []
    o.security_manager = SimpleNamespace(audit_logger=SimpleNamespace(record=lambda *a, **k: o.audited.append((a, k))))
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
    assert o.audited[0][1]["metadata"]["origin"] == "auto_resume"          # audited with its origin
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


def builtin(cap_id, *, confirm=False, plugin="builtin", user_switch=False):
    return SimpleNamespace(id=cap_id, requires_confirmation=confirm, plugin_id=plugin, requires_user_enable=user_switch)


@pytest.mark.asyncio
async def test_a_step_that_asks_first_on_a_builtin_keeps_the_plan_manual(rig, session_factory):
    plans, tm = await setup(rig, session_factory)
    plan = await make_plan(plans, "r1", caps=("files.read", "transfer.send"))
    o = make_orchestrator(plans, tm, builtins=[builtin("transfer.send", confirm=True)])
    assert await o._auto_resume_pass([plan.id]) == 0
    assert (await plans.get(plan.id))["status"] == "interrupted"


@pytest.mark.asyncio
async def test_a_switched_off_builtin_plugin_or_a_removed_capability_keeps_the_plan_manual(rig, session_factory):
    plans, tm = await setup(rig, session_factory)
    off = await make_plan(plans, "r1", caps=("notes.create",))
    removed = await make_plan(plans, "r2", caps=("old.capability",))
    on = await make_plan(plans, "r3", caps=("notes.create",))
    o = make_orchestrator(plans, tm, builtins=[builtin("notes.create", plugin="notes", user_switch=True)])
    assert await o._auto_resume_pass([off.id, removed.id]) == 0
    o = make_orchestrator(plans, tm, builtins=[builtin("notes.create", plugin="notes", user_switch=True)], enabled=["notes"])
    assert await o._auto_resume_pass([on.id]) == 1


@pytest.mark.asyncio
async def test_a_plan_with_recent_step_activity_is_not_too_old(rig, session_factory):
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import update
    from pai.storage.models import PlanModel
    plans, tm = await setup(rig, session_factory)
    plan = await make_plan(plans, "r1")
    async with session_factory() as db:
        await db.execute(update(PlanModel).where(PlanModel.id == plan.id)
                         .values(created_at=datetime.now(timezone.utc) - timedelta(hours=3)))
        await db.commit()
    o = make_orchestrator(plans, tm)
    assert await o._auto_resume_pass([plan.id]) == 0                     # started 3 h ago, nothing since
    assert (await plans.get(plan.id))["status"] == "interrupted"


@pytest.mark.asyncio
async def test_initialize_runs_the_pass_only_when_the_flag_is_on(rig, session_factory):
    """The startup path: initialize() sweeps the running plan to interrupted and, flag on, resumes it."""
    plans, tm = await setup(rig, session_factory)
    for flag, expected in ((False, 0), (True, 1)):
        running = await make_plan(plans, f"r-{flag}", status="executing")      # a new "crash" each time
        o = make_orchestrator(plans, tm)
        o.auto_resume_interrupted = flag
        for name in ("device_manager", "plugin_manager_", "security_manager_", "executor_manager", "agent_manager",
                     "memory_manager", "capability_resolver", "dag_scheduler"):
            setattr(o, name, None)
        o.task_manager = None                                             # recovery itself is covered elsewhere
        o.capability_router = SimpleNamespace(builtin_registry=None, _user_enabled_plugin_ids=lambda u: _empty())
        o.plugin_manager = None
        o.security_manager = None
        o.task_manager = SimpleNamespace(attempt_repo=tm.attempt_repo)
        o._irreversible_capabilities = lambda: set()
        o._unavailable_capabilities = lambda u, c: _empty()
        await o.initialize()
        assert len(o.started) == expected, flag
        if flag:
            assert (await plans.get(running.id))["status"] == "superseded"
        else:
            assert (await plans.get(running.id))["status"] == "interrupted"


async def _empty():
    return set()
