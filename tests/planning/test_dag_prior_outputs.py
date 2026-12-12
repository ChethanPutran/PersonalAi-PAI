"""DAGScheduler.execute(prior_outputs=...): steps that already completed are reused, not run again."""
import asyncio
import uuid

import pai.orchestration.builtin_plugin_list  # noqa: F401  registers which built-in outputs are trusted (taint allow-list)
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.planning.taint import TAINTED_INPUTS_KEY
from pai.tasks.models import TaskResult


class Bus:
    def __init__(self): self.events = []
    async def publish(self, event_type, data=None, **kw): self.events.append((getattr(event_type, "value", event_type), data or {}))


class TM:
    def __init__(self, outputs=None, fail=()):
        self.outputs, self.fail, self.ran = outputs or {}, set(fail), {}
    def is_initialized(self): return True
    async def run(self, spec, context, wait=True):
        self.ran[spec.id] = spec
        ok = spec.id not in self.fail
        return TaskResult(task_id=str(uuid.uuid4()), success=ok, output=self.outputs.get(spec.id), error=None if ok else "boom")


def ref(task, path=""):
    return {"$ref": {"task": task, "path": path}}


def go(specs, tm, prior=None, refs=True):
    bus = Bus()
    dag = DAGScheduler(event_bus=bus, task_manager=tm)
    dag.task_references = refs
    out = asyncio.run(asyncio.wait_for(
        dag.execute(specs, ExecutionContext(user_id="u", session_id="s"), prior_outputs=prior), timeout=5))
    return out, bus


def chain():
    a = TaskSpec(id="a", capability="time.now", parameters={})
    b = TaskSpec(id="b", capability="notes.add", parameters={"content": ref("a", "/iso")}, depends_on=["a"])
    return [a, b]


def test_a_reused_step_is_not_run_and_its_dependent_reads_its_stored_output():
    tm = TM({"b": {"ok": 1}})
    out, _ = go(chain(), tm, prior={"a": {"output": {"iso": "2026-12-12T10:00:00Z"}, "task_id": "rt-1"}})
    assert out.status == "completed" and set(out.completed) == {"a", "b"} and out.reused == ["a"]
    assert "a" not in tm.ran                                                    # not run again
    assert tm.ran["b"].parameters == {"content": "2026-12-12T10:00:00Z"}        # b's reference read the stored output


def test_a_reused_step_shows_up_in_the_results_like_a_step_that_ran():
    out, _ = go(chain(), TM(), prior={"a": {"output": {"iso": "x"}, "task_id": "rt-1", "device_id": "dev-9"}})
    res = {r.spec_id: r for r in out.results if getattr(r, "spec_id", None)}
    assert res["a"].success and res["a"].output == {"iso": "x"} and res["a"].task_id == "rt-1"
    assert res["a"].capability == "time.now" and res["a"].device_id == "dev-9"
    assert getattr(res["a"], "reused", None) is True and not getattr(res["b"], "reused", False)


def test_the_run_reports_the_reused_step_as_completed_in_the_event_stream():
    _, bus = go(chain(), TM(), prior={"a": {"output": {"iso": "x"}}})
    finished = {d["task_id"]: d["status"] for n, d in bus.events if n == "dag.task_finished"}
    assert finished == {"a": "completed", "b": "completed"}


def test_when_everything_is_reused_nothing_runs_and_the_run_completes():
    tm = TM()
    out, _ = go(chain(), tm, prior={"a": {"output": {"iso": "x"}}, "b": {"output": {"ok": 1}}})
    assert out.status == "completed" and tm.ran == {} and out.reused == ["a", "b"]


def test_ids_that_are_not_in_the_plan_are_ignored_and_other_steps_run_normally():
    tm = TM({"a": {"iso": "fresh"}})
    out, _ = go(chain(), tm, prior={"ghost": {"output": {"x": 1}}})
    assert out.reused == [] and "a" in tm.ran and "b" in tm.ran


def test_a_failed_step_after_a_reused_one_still_fails_the_run_and_skips_its_dependents():
    a = TaskSpec(id="a", capability="time.now", parameters={})
    b = TaskSpec(id="b", capability="notes.add", parameters={}, depends_on=["a"])
    c = TaskSpec(id="c", capability="notes.add", parameters={}, depends_on=["b"])
    out, _ = go([a, b, c], TM(fail=["b"]), prior={"a": {"output": {}}})
    assert out.status == "failed" and out.failed == ["b"] and out.skipped == ["c"] and out.reused == ["a"]


def test_taint_follows_a_reused_output_exactly_as_for_a_step_that_ran():
    web = TaskSpec(id="a", capability="web.search", parameters={"query": "q"})
    use = TaskSpec(id="b", capability="notes.add", parameters={"content": ref("a", "/text")}, depends_on=["a"])
    tm = TM()
    go([web, use], tm, prior={"a": {"output": {"text": "from the web"}}})
    assert tm.ran["b"].metadata.get(TAINTED_INPUTS_KEY) == ["content"]
    tm2 = TM()
    go(chain(), tm2, prior={"a": {"output": {"iso": "x"}}})                    # time.now is the user's own data
    assert not (tm2.ran["b"].metadata or {}).get(TAINTED_INPUTS_KEY)


def test_taint_passes_through_a_reused_step_that_itself_read_untrusted_input():
    web = TaskSpec(id="a", capability="web.search", parameters={"query": "q"})
    mid = TaskSpec(id="b", capability="time.now", parameters={"x": ref("a", "/text")}, depends_on=["a"])
    use = TaskSpec(id="c", capability="notes.add", parameters={"content": ref("b", "/iso")}, depends_on=["b"])
    tm = TM()
    go([web, mid, use], tm, prior={"a": {"output": {"text": "t"}}, "b": {"output": {"iso": "x"}}})
    assert tm.ran["c"].metadata.get(TAINTED_INPUTS_KEY)                         # b is trusted by capability, but read from a
