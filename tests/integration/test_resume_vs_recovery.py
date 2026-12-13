"""A step in flight when the server stopped must not run twice (recovery AND a plan resume), ISS-0269.

At startup `TaskManager.recover_unfinished` re-sends tasks that were in flight, under their ORIGINAL idempotency key
(`<request_id>:<spec id>`). A plan resume used to run every step without a completed output as a NEW task under a FRESH
request id: a different key, so the device's key de-duplication could not tell the two sends apart (reproduced as three
sends of one step). Now `prepare_resume` ADOPTS the task an earlier run still owns (`ExecutionContext.adopted_tasks`) and
`TaskManager.run` joins it. The tests drive the real recovery, the real resume preparation and the real DAG scheduler
against a scripted device.
"""
import asyncio
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from pai.orchestration.orchestrator import TaskOrchestrator
from pai.plans.record import plan_row
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import Plan
from pai.storage.repositories.plan import PlanRepository
from pai.storage.repositories.task import TaskRepository
from pai.storage.repositories.task_attempt import TaskAttemptRepository
from pai.tasks.models import TaskStatus, TaskType
from rig import rig, spec  # noqa: F401
from test_retry_idempotency_recovery import Device, ctx, ok

ORIGINAL = "req-orig"


@pytest_asyncio.fixture
async def session_factory(tmp_path):
    """A FILE database with a normal pool (see test_recovery_repository.py for why not the shared in-memory one)."""
    from pai.storage.database import Base
    from pai.storage import models  # noqa: F401

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'resume.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    await engine.dispose()


async def _wait(predicate, tries=200):
    for _ in range(tries):
        await asyncio.sleep(.05)
        if await predicate():
            return True
    return False


async def crash_with_step_in_flight(rig, session_factory, dev, *, with_dependent=False, retryable=True, hard=False):
    """Run the plan under ORIGINAL, stop the server while step `a` is on the device, leave its plan interrupted."""
    import dataclasses
    plans = PlanRepository(session_factory)
    step = spec("a", kind=TaskType.LONG_RUNNING, capability="monitor.watch")
    if not retryable:
        step = dataclasses.replace(step, retryable=False)
    steps = [step] + ([spec("b", deps=["a"])] if with_dependent else [])
    plan = Plan(goal="watch the training job", tasks=steps)
    await plans.create(plan_row(plan, goal_id=ORIGINAL, user_id="u", session_id="s", request_id=ORIGINAL))
    tm1 = await rig.make_tm(store_=TaskRepository(session_factory))
    run = asyncio.create_task(DAGScheduler(event_bus=rig.bus, task_manager=tm1).execute(steps, ctx(ORIGINAL)))

    async def delivered():
        return len(dev.invokes) >= 1
    assert await _wait(delivered)
    await tm1.shutdown()                                   # "server stops"
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    if hard:                                               # a crash, not a graceful stop: the row still says RUNNING
        from datetime import datetime, timezone
        repo = TaskRepository(session_factory)
        t = await repo.get_by_idempotency_key(f"{ORIGINAL}:a")
        t.status, t.dispatched_at, t.retryable = TaskStatus.RUNNING, datetime.now(timezone.utc), retryable   # as a manifest `retryable: false` would give
        await repo.save(t)
    await plans.set_status(plan.id, "interrupted")         # what the startup sweep does
    return plan, plans


def orchestrator_for(plans, tm):
    """The orchestrator pieces `prepare_resume` uses, with the REAL task manager (attempts and recovered tasks)."""
    o = TaskOrchestrator.__new__(TaskOrchestrator)
    o.plan_repo = plans
    o.task_manager = tm
    return o


async def resume_like_the_route(o, plan, tm):
    """`POST /plans/{id}/resume` -> `prepare_resume` -> `run_resume` -> the DAG with the stored outputs."""
    job = await o.prepare_resume(plan_id=plan.id, user_id="u")
    await DAGScheduler(event_bus=tm._event_bus, task_manager=tm).execute(job.specs, job.context, prior_outputs=job.prior)


@pytest.mark.asyncio

async def test_resume_while_recovery_still_owns_the_step_does_not_start_it_again(rig, session_factory):
    async def hold(n, f):                                  # the step never finishes: first send, then recovery's send
        await asyncio.sleep(30)
    dev = Device(rig, hold)
    plan, plans = await crash_with_step_in_flight(rig, session_factory, dev)

    tm2 = await rig.make_tm(store_=TaskRepository(session_factory))        # "new process": recovery re-sends step a
    tm2.attempt_repo = TaskAttemptRepository(session_factory)

    async def recovered_sent():
        return len(dev.invokes) >= 2
    assert await _wait(recovered_sent), "recovery should have re-sent the step"

    o = orchestrator_for(plans, tm2)
    resume = asyncio.create_task(resume_like_the_route(o, plan, tm2))
    await asyncio.sleep(1.0)                               # room for a second send, if the resume makes one
    resume.cancel()
    await asyncio.gather(resume, return_exceptions=True)
    await dev.close()

    keys = [f["idempotency_key"] for f in dev.invokes]
    assert keys == [f"{ORIGINAL}:a", f"{ORIGINAL}:a"], f"step a was sent {len(keys)} times with keys {keys}"


@pytest.mark.asyncio
async def test_resume_after_recovery_finished_the_step_reuses_its_output_and_sends_nothing(rig, session_factory):
    async def hang_then_ok(n, f):
        if n == 1:
            await asyncio.sleep(30)                        # in flight when the server stopped
        else:
            await ok(rig, f)                               # recovery's re-send completes
    dev = Device(rig, hang_then_ok)
    plan, plans = await crash_with_step_in_flight(rig, session_factory, dev)

    repo2 = TaskRepository(session_factory)
    attempts = TaskAttemptRepository(session_factory)
    tm2 = await rig.make_tm(store_=repo2)
    tm2.attempt_repo = attempts
    stored = await repo2.get_by_idempotency_key(f"{ORIGINAL}:a")

    async def finished():
        return (await repo2.require(stored.id)).status == TaskStatus.COMPLETED
    assert await _wait(finished)
    assert await _wait(lambda: _has_attempt(attempts, ORIGINAL))

    await resume_like_the_route(orchestrator_for(plans, tm2), plan, tm2)
    await dev.close()
    assert [f["idempotency_key"] for f in dev.invokes] == [f"{ORIGINAL}:a", f"{ORIGINAL}:a"]     # original + recovery, none from the resume


async def _has_attempt(attempts, request_id):
    return bool(await attempts.latest_completed_outputs(request_id, user_id="u"))


@pytest.mark.asyncio
async def test_the_resumed_plan_waits_for_the_adopted_step_and_runs_its_dependents(rig, session_factory):
    async def slow_recovery(n, f):
        if n == 1:
            await asyncio.sleep(30)                        # in flight when the server stopped
        else:
            await asyncio.sleep(0.4)                       # recovery's re-send is still running when the resume starts
            await ok(rig, f)
    dev = Device(rig, slow_recovery)
    plan, plans = await crash_with_step_in_flight(rig, session_factory, dev, with_dependent=True)
    tm2 = await rig.make_tm(store_=TaskRepository(session_factory))
    tm2.attempt_repo = TaskAttemptRepository(session_factory)
    assert await _wait(lambda: _sent(dev, 2))

    job = await orchestrator_for(plans, tm2).prepare_resume(plan_id=plan.id, user_id="u")
    assert set(job.adopted) == {"a"} and job.prior == {}
    res = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=tm2).execute(
        job.specs, job.context, prior_outputs=job.prior), 10)
    await dev.close()

    assert sorted(res.completed) == ["a", "b"] and not res.failed
    keys = [f["idempotency_key"] for f in dev.invokes]
    assert keys.count(f"{ORIGINAL}:a") == 2 and len(keys) == 3          # a: original + recovery; b: the resume's own
    assert keys[-1] == f"{job.context.request_id}:b"


@pytest.mark.asyncio
async def test_a_step_recovery_refused_to_resend_is_not_sent_by_the_resume_either(rig, session_factory):
    """Not retryable and already on the device: it may have run. Recovery fails it ("Interrupted by a restart"); the
    resume reports that, it does not send the step again."""
    async def hold(n, f):
        await asyncio.sleep(30)
    dev = Device(rig, hold)
    plan, plans = await crash_with_step_in_flight(rig, session_factory, dev, retryable=False, hard=True)
    repo2 = TaskRepository(session_factory)
    tm2 = await rig.make_tm(store_=repo2)
    tm2.attempt_repo = TaskAttemptRepository(session_factory)
    stored = await repo2.get_by_idempotency_key(f"{ORIGINAL}:a")
    assert (await repo2.require(stored.id)).status == TaskStatus.FAILED

    job = await orchestrator_for(plans, tm2).prepare_resume(plan_id=plan.id, user_id="u")
    assert job.adopted == {"a": stored.id}
    res = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=tm2).execute(
        job.specs, job.context, prior_outputs=job.prior), 10)
    await dev.close()
    assert res.failed == ["a"] and len(dev.invokes) == 1                 # only the original send, ever


# ---- which tasks are adopted --------------------------------------------------------------------------------------

def _task(key, status, error=None, user="u"):
    from pai.tasks.models import Task
    t = Task(name="x", type=TaskType.ONE_SHOT, capability="files.read", user_id=user, session_id="s", idempotency_key=key,
             spec_id=key.rsplit(":", 1)[-1])
    t.status, t.error = status, error
    return t


@pytest.mark.asyncio
async def test_only_unfinished_completed_and_refused_tasks_are_adopted_and_the_newest_request_wins(rig):
    store = rig.tm.store
    cases = {
        "run": _task("r1:run", TaskStatus.RUNNING), "wait": _task("r1:wait", TaskStatus.INITIALIZED),
        "done": _task("r1:done", TaskStatus.COMPLETED),
        "refused": _task("r1:refused", TaskStatus.FAILED, error=rig.tm.INTERRUPTED_NOT_RETRYABLE),
        "boom": _task("r1:boom", TaskStatus.FAILED, error="the device said no"),
        "stopped": _task("r1:stopped", TaskStatus.CANCELLED),
        "newer": _task("r2:newer", TaskStatus.RUNNING), "older": _task("r1:newer", TaskStatus.COMPLETED),
        "stage2": _task("r1:s2:next", TaskStatus.RUNNING),
    }
    for t in cases.values():
        await store.create(t)
    got = await rig.tm.adoptable_tasks(["r1", "r2"], ["run", "wait", "done", "refused", "boom", "stopped", "newer", "none"],
                                       stage=1, user_id="u", session_id="s")
    assert got == {"run": cases["run"].id, "wait": cases["wait"].id, "done": cases["done"].id,
                   "refused": cases["refused"].id, "newer": cases["newer"].id}
    assert await rig.tm.adoptable_tasks(["r1"], ["next", "run"], stage=2, user_id="u", session_id="s") == {"next": cases["stage2"].id}
    assert await rig.tm.adoptable_tasks(["r1"], ["run"], stage=1, user_id="intruder", session_id="s") == {}


async def _sent(dev, n):
    return len(dev.invokes) >= n
