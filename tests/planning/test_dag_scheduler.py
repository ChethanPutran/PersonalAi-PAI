"""DAGScheduler: parallel independents, sequential dependents, failures, events."""
import asyncio
import time
import uuid

import pytest

from pai.event_bus.events import EventType
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.models import TaskResult


class FakeBus:
    def __init__(self): self.events = []
    async def publish(self, event_type, data=None, *, source=None, distributed=True, **kw):
        self.events.append((getattr(event_type, "value", event_type), data or {}))


class FakeTaskManager:
    """Mimics TaskManager.run: returns a TaskResult keyed by a *runtime* uuid, not the spec id."""
    def __init__(self, durations=None, fail=(), raise_=()):
        self.durations, self.fail, self.raise_ = durations or {}, set(fail), set(raise_)
        self.log = []           # (event, spec_id, t)
        self.runs = []
    def is_initialized(self): return True
    async def run(self, spec, context, wait=True):
        self.runs.append(spec.id)
        self.log.append(("start", spec.id, time.perf_counter()))
        await asyncio.sleep(self.durations.get(spec.id, 0.05))
        self.log.append(("end", spec.id, time.perf_counter()))
        if spec.id in self.raise_:
            raise PermissionError("denied")
        if not wait:
            return None
        return TaskResult(task_id=str(uuid.uuid4()), success=spec.id not in self.fail,
                          error="boom" if spec.id in self.fail else None)


def _spec(i, deps=()):
    return TaskSpec(id=i, name=i, input=i, type="one_shot", capability="chat.reply", depends_on=list(deps))


def _run(specs, tm, max_concurrency=4, wait=True):
    bus = FakeBus()
    dag = DAGScheduler(event_bus=bus, task_manager=tm, max_concurrency=max_concurrency)
    ctx = ExecutionContext(user_id="u", session_id="s")
    async def go():
        out = await asyncio.wait_for(dag.execute(specs, ctx, wait=wait), timeout=5)
        await asyncio.sleep(0.05)   # let fire-and-forget emits land
        return out
    return asyncio.run(go()), bus, tm


def _t(tm, ev, i): return next(t for e, s, t in tm.log if e == ev and s == i)


def test_independent_tasks_run_in_parallel():
    out, _, tm = _run([_spec("a"), _spec("b"), _spec("c")], FakeTaskManager({"a": .3, "b": .3, "c": .3}))
    assert out.status == "completed"
    assert max(_t(tm, "end", x) for x in "abc") - min(_t(tm, "start", x) for x in "abc") < .5   # ~0.3 not 0.9


def test_dependents_run_after_dependencies_chain():
    out, _, tm = _run([_spec("a"), _spec("b", ["a"]), _spec("c", ["b"])], FakeTaskManager())
    assert out.status == "completed", out
    assert _t(tm, "end", "a") <= _t(tm, "start", "b") and _t(tm, "end", "b") <= _t(tm, "start", "c")


def test_dependent_starts_as_soon_as_its_own_deps_finish_not_after_slow_sibling():
    # a fast, slow independent, b depends only on a. b must not wait for 'slow'.
    out, _, tm = _run([_spec("a"), _spec("slow"), _spec("b", ["a"])],
                      FakeTaskManager({"a": .05, "slow": .6, "b": .05}))
    assert _t(tm, "start", "b") < _t(tm, "end", "slow")


def test_max_concurrency_respected():
    out, _, tm = _run([_spec(str(i)) for i in range(6)], FakeTaskManager({str(i): .1 for i in range(6)}), max_concurrency=2)
    live = peak = 0
    for e, _, _ in sorted(tm.log, key=lambda x: x[2]):
        live += 1 if e == "start" else -1
        peak = max(peak, live)
    assert peak <= 2


def test_failed_dependency_skips_dependents_but_runs_independents():
    out, bus, tm = _run([_spec("a"), _spec("b", ["a"]), _spec("c")], FakeTaskManager(fail={"a"}))
    assert out.status == "failed"
    assert "b" not in tm.runs and "c" in tm.runs
    assert any(getattr(r, "status", None) == "skipped" and r.task_id == "b" for r in out.results)


def test_exception_in_one_task_does_not_abort_dag():
    out, _, tm = _run([_spec("a"), _spec("b", ["a"]), _spec("c")], FakeTaskManager(raise_={"a"}))
    assert out.status == "failed" and "c" in tm.runs and "b" not in tm.runs


def test_wait_false_runs_each_task_once():
    out, _, tm = _run([_spec("a"), _spec("b")], FakeTaskManager(), wait=False)
    assert sorted(tm.runs) == ["a", "b"]


def test_cycle_rejected():
    with pytest.raises(RuntimeError):
        _run([_spec("a", ["b"]), _spec("b", ["a"])], FakeTaskManager())


def test_dag_events_emitted_with_session_for_filtering():
    out, bus, _ = _run([_spec("a"), _spec("b", ["a"])], FakeTaskManager())
    kinds = [k for k, _ in bus.events]
    assert kinds[0] == EventType.DAG_STARTED.value and kinds[-1] == EventType.DAG_COMPLETED.value
    assert all(d.get("session_id") == "s" for _, d in bus.events), bus.events


def test_every_result_says_which_capability_it_belongs_to_even_when_skipped():
    """TaskResult.task_id is the runtime id, so the capability must travel on the result itself (the reply's
    'what actually ran' list is built from it)."""
    specs = [TaskSpec(id="a", name="a", input="a", type="one_shot", capability="files.write"),
             TaskSpec(id="b", name="b", input="b", type="one_shot", capability="browser.navigate", depends_on=["a"])]
    out, _bus, _tm = _run(specs, FakeTaskManager(fail={"a"}))
    dumped = {(r.model_dump(mode="json").get("capability")) for r in out.results}
    assert dumped == {"files.write", "browser.navigate"}
    assert any(getattr(r, "spec_id", None) == "a" for r in out.results)


def test_a_task_spec_read_back_from_a_dict_keeps_the_dataclass_retry_default():
    """from_dict used to default retry_count to 0 while the dataclass says 3: a spec without the key changed meaning."""
    from pai.planning.models import TaskSpec
    d = TaskSpec(id="a", name="a", input="", type="one_shot", capability="notification.send").to_dict()
    assert TaskSpec.from_dict(d).retry_count == d["retry_count"] == 3
    d.pop("retry_count")
    assert TaskSpec.from_dict(d).retry_count == 3
    d["retry_count"] = 0
    assert TaskSpec.from_dict(d).retry_count == 0                       # an explicit 0 still means 0

def test_duplicate_task_ids_are_refused_like_a_cycle_and_nothing_runs():
    """A later task with the same id used to overwrite the earlier one: that step silently never ran."""
    tm = FakeTaskManager()
    with pytest.raises(RuntimeError, match="duplicate"):
        _run([_spec("a"), _spec("b"), _spec("a")], tm)
    assert tm.runs == []


def test_overlapping_runs_with_one_request_id_do_not_remove_each_others_live_entry():
    """_runs was a plain assignment and pop: the run that finished first removed the other run's entry, so the
    admin's cancel/kill of the still-running one answered NOT_FOUND."""
    async def go():
        tm = FakeTaskManager({"fast": .05, "slow": .6, "mid": .3})
        dag = DAGScheduler(event_bus=FakeBus(), task_manager=tm)
        ctx = ExecutionContext(user_id="u", session_id="s", request_id="same-request")
        slow = asyncio.create_task(dag.execute([_spec("slow")], ctx))
        await asyncio.sleep(.05)
        mid = asyncio.create_task(dag.execute([_spec("mid")], ctx))
        await asyncio.sleep(.05)
        assert set(dag._runs["same-request"].task_map) == {"mid"}          # the newest owns the slot
        await dag.execute([_spec("fast")], ctx)                            # newest of all, ends first
        after_fast = set(dag._runs["same-request"].task_map)               # ... and hands the slot back
        await mid
        after_mid = set(dag._runs["same-request"].task_map)                # the middle one is gone: slow is left
        await slow
        return after_fast, after_mid, dict(dag._runs)
    after_fast, after_mid, left = asyncio.run(go())
    assert after_fast == {"mid"} and after_mid == {"slow"}
    assert left == {}                                                      # everything is cleaned up at the end


def test_a_run_that_ends_while_a_newer_one_owns_the_slot_unlinks_itself():
    async def go():
        tm = FakeTaskManager({"old": .1, "new": .5})
        dag = DAGScheduler(event_bus=FakeBus(), task_manager=tm)
        ctx = ExecutionContext(user_id="u", session_id="s", request_id="r")
        old = asyncio.create_task(dag.execute([_spec("old")], ctx))
        await asyncio.sleep(.03)
        new = asyncio.create_task(dag.execute([_spec("new")], ctx))
        await old                                                          # the OLDER one finishes first
        mid_state = set(dag._runs["r"].task_map), dag._runs["r"].shadowed
        await new
        return mid_state, dict(dag._runs)
    (live, shadowed), left = asyncio.run(go())
    assert live == {"new"} and shadowed is None and left == {}


def test_a_single_run_still_leaves_no_entry_behind():
    async def go():
        dag = DAGScheduler(event_bus=FakeBus(), task_manager=FakeTaskManager())
        await dag.execute([_spec("a")], ExecutionContext(user_id="u", session_id="s"))
        return dag._runs
    assert asyncio.run(go()) == {}
