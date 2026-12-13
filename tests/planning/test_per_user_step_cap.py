"""``orchestrator.max_parallel_steps_per_user``: one user's steps across ALL their runs are capped."""
import asyncio
from types import SimpleNamespace

import pytest

from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.models import TaskResult


class Bus:
    async def publish(self, *a, **k): ...


class CountingTM:
    """Runs each step for ``dur`` seconds and records the most steps that ran at once, overall and per user."""

    def __init__(self, dur=0.08):
        self.dur, self.active, self.peak = dur, {}, {}
        self.store = SimpleNamespace(list=self._list)

    def is_initialized(self): return True
    async def _list(self, **_k): return []
    async def cancel(self, *_a, **_k): ...

    async def run(self, spec, context, wait=True):
        u = context.user_id
        self.active[u] = self.active.get(u, 0) + 1
        self.peak[u] = max(self.peak.get(u, 0), self.active[u])
        try:
            await asyncio.sleep(self.dur)
            return TaskResult(task_id=f"rt-{context.request_id}-{spec.id}", success=True)
        finally:
            self.active[u] -= 1


def spec(i):
    return TaskSpec(id=i, name=i, input=i, type="one_shot", capability="x.y")


def ctx(rid, user="u"):
    c = ExecutionContext(user_id=user, session_id="s")
    c.request_id = rid
    return c


def specs(n, prefix="t"):
    return [spec(f"{prefix}{i}") for i in range(n)]


@pytest.mark.asyncio
async def test_two_runs_of_one_user_together_stay_under_the_cap():
    tm = CountingTM()
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm, max_concurrency=4, max_steps_per_user=3)
    await asyncio.gather(dag.execute(specs(4), ctx("r1")), dag.execute(specs(4), ctx("r2")))
    assert tm.peak["u"] == 3                                   # 8 steps wanted 8 at once (4 per run): held to 3


@pytest.mark.asyncio
async def test_no_cap_by_default():
    tm = CountingTM()
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm, max_concurrency=4)
    await asyncio.gather(dag.execute(specs(4), ctx("r1")), dag.execute(specs(4), ctx("r2")))
    assert tm.peak["u"] == 8


@pytest.mark.asyncio
async def test_another_user_is_not_held_up_by_a_busy_one():
    tm = CountingTM()
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm, max_concurrency=4, max_steps_per_user=1)
    await asyncio.gather(dag.execute(specs(3), ctx("r1", "alice")), dag.execute(specs(3), ctx("r2", "bob")))
    assert tm.peak == {"alice": 1, "bob": 1}                   # each ran one at a time, but they ran side by side


@pytest.mark.asyncio
async def test_every_step_still_runs_and_the_slots_are_forgotten_afterwards():
    tm = CountingTM(0.02)
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm, max_concurrency=4, max_steps_per_user=2)
    await asyncio.gather(*[dag.execute(specs(3, f"a{i}"), ctx(f"r{i}")) for i in range(3)])
    snaps = [await dag.snapshot(f"r{i}") for i in range(3)]
    assert all(s.counts.completed == 3 for s in snaps)
    assert dag._user_slots == {}                               # nothing held, nothing waiting: nothing kept


@pytest.mark.asyncio
async def test_a_run_cancelled_while_waiting_for_a_turn_leaks_no_slot():
    tm = CountingTM(0.2)
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm, max_concurrency=4, max_steps_per_user=1)
    first = asyncio.create_task(dag.execute(specs(1, "a"), ctx("r1")))
    await asyncio.sleep(0.02)
    second = asyncio.create_task(dag.execute(specs(1, "b"), ctx("r2")))    # waits for the user's only slot
    await asyncio.sleep(0.02)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    await first
    assert dag._user_slots == {}
    await dag.execute(specs(1, "c"), ctx("r3"))                # the slot is usable again
    assert tm.peak["u"] == 1


def test_system_work_without_a_user_is_never_limited():
    dag = DAGScheduler(event_bus=Bus(), task_manager=CountingTM(), max_steps_per_user=1)
    assert not isinstance(dag._user_slot(None), type(dag._user_slot("alice")))     # a no-op, not a slot
    assert dag._user_slots == {"alice": dag._user_slots["alice"]} and "None" not in dag._user_slots
