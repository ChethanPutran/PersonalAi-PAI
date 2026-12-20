"""DAG events carry what the chat's plan card shows: the plan before any step runs, titles, devices, durations."""

import asyncio

from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_models import DagStartedEvent, DagTaskFinishedEvent, DagTaskStartedEvent
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import STEP_TITLE_MAX_CHARS, TaskSpec
from pai.tasks.models import TaskResult


class FakeBus:
    def __init__(self):
        self.events = []

    async def publish(self, event_type, data=None, *, source=None, distributed=True, **kw):
        self.events.append((getattr(event_type, "value", event_type), data or {}))


class FakeTaskManager:
    def is_initialized(self):
        return True

    async def run(self, spec, context, wait=True):
        await asyncio.sleep(0.02)
        return TaskResult(task_id=f"rt-{spec.id}", success=True, device_id="laptop-1")


def _run(specs, stage=1):
    bus = FakeBus()
    dag = DAGScheduler(event_bus=bus, task_manager=FakeTaskManager(), max_concurrency=4)
    ctx = ExecutionContext(user_id="u", session_id="s", request_id="r1", stage=stage)

    async def go():
        await asyncio.wait_for(dag.execute(specs, ctx), timeout=5)
        await asyncio.sleep(0.05)  # fire-and-forget emits land

    asyncio.run(go())
    return bus.events


def test_the_plan_is_announced_before_any_step_with_titles_devices_and_edges():
    specs = [
        TaskSpec(id="task_1", name="Read disk-policy.md", capability="files.read", preferred_device="laptop-1"),
        TaskSpec(id="task_2", name="Measure the folders in /var/log", capability="files.du", depends_on=["task_1"]),
    ]
    events = _run(specs, stage=2)
    names = [e for e, _ in events]
    assert names.index("dag.started") < names.index("dag.task_started")
    started = DagStartedEvent.model_validate(next(d for e, d in events if e == "dag.started"))
    assert started.stage == 2
    assert [(s.task_id, s.title, s.device_id, s.depends_on) for s in started.steps] == [
        ("task_1", "Read disk-policy.md", "laptop-1", []),
        ("task_2", "Measure the folders in /var/log", None, ["task_1"]),
    ]


def test_step_events_carry_title_device_and_the_duration_on_finish():
    events = _run([TaskSpec(id="task_1", name="Read disk-policy.md", capability="files.read", preferred_device="p")])
    start = DagTaskStartedEvent.model_validate(next(d for e, d in events if e == "dag.task_started"))
    assert (start.title, start.device_id) == ("Read disk-policy.md", "p")  # the planned device
    end = DagTaskFinishedEvent.model_validate(next(d for e, d in events if e == "dag.task_finished"))
    assert end.title == "Read disk-policy.md" and end.device_id == "laptop-1"  # the device that ran it
    assert isinstance(end.duration_ms, int) and end.duration_ms >= 15


def test_a_skipped_step_has_a_title_and_no_duration():
    class Failing(FakeTaskManager):
        async def run(self, spec, context, wait=True):
            return TaskResult(task_id="x", success=False, error="boom")

    bus = FakeBus()
    dag = DAGScheduler(event_bus=bus, task_manager=Failing(), max_concurrency=4)
    specs = [
        TaskSpec(id="a", name="First", capability="x.y"),
        TaskSpec(id="b", name="Second", capability="x.y", depends_on=["a"]),
    ]

    async def go():
        await dag.execute(specs, ExecutionContext(user_id="u", session_id="s"))
        await asyncio.sleep(0.05)

    asyncio.run(go())
    skipped = next(d for e, d in bus.events if e == "dag.task_finished" and d["task_id"] == "b")
    assert skipped["status"] == "skipped" and skipped["title"] == "Second" and skipped["duration_ms"] is None


def test_title_is_the_planner_name_on_one_line_and_bounded():
    assert TaskSpec(id="t", name="  Read\n  the   file ", capability="files.read").title == "Read the file"
    assert TaskSpec(id="t", capability="files.read").title == "files.read"  # no name: the capability
    assert TaskSpec(id="t", name="files.read_task", capability="files.read").title == "files.read"  # placeholder
    long = TaskSpec(id="t", name="word " * 40, capability="x.y").title
    assert len(long) <= STEP_TITLE_MAX_CHARS and long.endswith("…")


def test_a_finished_step_carries_its_result_line_and_a_failed_one_none():
    """The chat's activity feed shows what a step produced (PAI-FE-014), built from the output's shape."""

    class Listing(FakeTaskManager):
        async def run(self, spec, context, wait=True):
            if spec.id == "bad":
                return TaskResult(task_id="x", success=False, error="boom", output={"entries": ["a"]})
            return TaskResult(task_id="x", success=True, output={"ok": True, "data": {"entries": ["a.txt", "b.txt"]}})

    bus = FakeBus()
    dag = DAGScheduler(event_bus=bus, task_manager=Listing(), max_concurrency=4)
    specs = [TaskSpec(id="good", name="Listing files", capability="files.list"), TaskSpec(id="bad", capability="x.y")]

    async def go():
        await dag.execute(specs, ExecutionContext(user_id="u", session_id="s"))
        await asyncio.sleep(0.05)

    asyncio.run(go())
    ends = {
        e.task_id: e
        for e in (DagTaskFinishedEvent.model_validate(d) for k, d in bus.events if k == "dag.task_finished")
    }
    assert ends["good"].summary == "2 entries"
    assert ends["bad"].summary is None
