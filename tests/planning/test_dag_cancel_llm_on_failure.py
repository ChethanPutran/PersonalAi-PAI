"""When one step fails, model calls still running are cancelled and the plan ends as failed at once."""
import asyncio
import time
import uuid
from types import SimpleNamespace

import pytest

from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.llm_tasks import is_llm_task
from pai.planning.models import TaskSpec
from pai.tasks.models import TaskResult


class Bus:
    async def publish(self, *a, **k): pass


class Store:
    async def list(self, **k): return []


class TM:
    """files.list fails after 50 ms; every other step sleeps `slow` seconds, then succeeds."""
    def __init__(self, slow=5.0):
        self.slow, self.started, self.cancelled, self.finished = slow, [], [], []
        self.store = Store()

    def is_initialized(self): return True

    async def run(self, spec, context, wait=True):
        self.started.append(spec.id)
        try:
            if spec.capability == "files.list":
                await asyncio.sleep(0.05)
                return TaskResult(task_id=str(uuid.uuid4()), success=False, error="That path does not exist.")
            await asyncio.sleep(0.2 if spec.capability == "files.stat" else self.slow)    # the device step is quick
            self.finished.append(spec.id)
            return TaskResult(task_id=str(uuid.uuid4()), success=True, output={"text": "x"})
        except asyncio.CancelledError:
            self.cancelled.append(spec.id)
            raise


def go(specs, tm, **flags):
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm)
    for k, v in flags.items():
        setattr(dag, k, v)
    t0 = time.monotonic()
    out = asyncio.run(asyncio.wait_for(dag.execute(specs, ExecutionContext(user_id="u", session_id="s")), timeout=10))
    return out, time.monotonic() - t0


def specs():
    return [TaskSpec(id="a", capability="files.list", parameters={"path": "/x"}),
            TaskSpec(id="b", capability="text.summarize", parameters={"text": "hello"}),        # independent model call
            TaskSpec(id="c", capability="files.stat", parameters={"path": "/y"})]               # independent device step


def test_a_running_model_call_is_cancelled_when_a_sibling_step_fails():
    tm = TM(slow=3.0)
    out, took = go(specs(), tm)
    assert took < 2.0                                    # did not wait for the 3 s model call
    assert "b" in tm.cancelled and "b" not in tm.finished
    assert out.status.value == "failed" and "a" in out.failed


def test_a_device_step_is_left_to_finish():
    tm = TM(slow=0.4)
    out, _ = go(specs(), tm)
    assert "c" in tm.finished and "c" not in tm.cancelled      # files.stat is not a model call (and it was still running)


def test_the_switch_turns_it_off():
    tm = TM(slow=0.3)
    out, _ = go(specs(), tm, cancel_llm_on_failure=False)
    assert "b" in tm.finished and not tm.cancelled


@pytest.mark.parametrize("cap,expected", [("llm_reason", True), ("text.summarize", True), ("document.ask", True),
                                          ("files.list", False), ("transfer.send", False), ("shell.exec", False), ("", False)])
def test_which_steps_are_model_calls(cap, expected):
    assert is_llm_task(cap) is expected
