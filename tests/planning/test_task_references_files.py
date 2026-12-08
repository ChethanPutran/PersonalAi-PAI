"""Task references, Phase 2: file handles (planning/artifacts.py, DAGScheduler, TaskManager device check)."""
import asyncio
import uuid

import pytest

from pai.observability.sensitive import mask_parameters
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.artifacts import FILE_REFS_KEY, file_from_output, is_file_param
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.models import TaskResult

PHOTO = "/data/user/0/app/cache/IMG_1.jpg"


def ref(task, path=""):
    return {"$ref": {"task": task, **({"path": path} if path else {})}}


class Bus:
    async def publish(self, *a, **k): pass


class TM:
    def __init__(self, outputs, device="phone"):
        self.outputs, self.device, self.ran = outputs, device, {}
    def is_initialized(self): return True
    async def run(self, spec, context, wait=True):
        self.ran[spec.id] = spec
        return TaskResult(task_id=str(uuid.uuid4()), success=True, output=self.outputs.get(spec.id),
                          device_id=self.device)


def go(specs, tm):
    dag = DAGScheduler(event_bus=Bus(), task_manager=tm)
    dag.task_references = True
    return asyncio.run(asyncio.wait_for(dag.execute(specs, ExecutionContext(user_id="u", session_id="s")), timeout=5))


def snap():
    return TaskSpec(id="a", capability="camera.capture", parameters={})


def test_handle_comes_from_a_producer_with_a_device_and_an_absolute_path():
    h = file_from_output("camera.capture", {"ok": True, "path": PHOTO}, "phone", "a")
    assert (h.name, h.media_type, h.device_id) == ("IMG_1.jpg", "image/jpeg", "phone")
    assert file_from_output("web.search", {"path": PHOTO}, "phone", "a") is None
    assert file_from_output("camera.capture", {"path": "relative.jpg"}, "phone", "a") is None
    assert file_from_output("camera.capture", {"path": PHOTO}, None, "a") is None
    assert is_file_param("files.read", "path") and not is_file_param("files.write", "path")


@pytest.mark.parametrize("pointer", ["", "/path"])
def test_a_file_reference_becomes_the_path_pinned_to_the_producing_device(pointer):
    tm = TM({"a": {"ok": True, "path": PHOTO}})
    out = go([snap(), TaskSpec(id="b", capability="files.stat", parameters={"path": ref("a", pointer)})], tm)
    assert out.status == "completed"
    b = tm.ran["b"]
    assert b.parameters == {"path": PHOTO} and b.preferred_device == "phone"
    assert b.metadata[FILE_REFS_KEY] == {"path": "phone"}
    assert mask_parameters("files.stat", b.parameters)  # still masked for traces via hide_referenced


def test_a_file_is_refused_by_parameters_that_do_not_take_files():
    tm = TM({"a": {"ok": True, "path": PHOTO}})
    out = go([snap(), TaskSpec(id="b", capability="notes.add", parameters={"content": ref("a")})], tm)
    assert "b" not in tm.ran and "b" in {s.task_id for s in out.results if getattr(s, "error", None)} | set(out.failed)


def test_text_can_never_fill_a_path_parameter():
    a = TaskSpec(id="a", capability="web.search", parameters={"query": "q"})
    b = TaskSpec(id="b", capability="files.stat", parameters={"path": ref("a", "/text")})
    tm = TM({"a": {"text": "/etc/passwd"}})
    out = go([a, b], tm)
    assert "b" not in tm.ran and "b" in set(out.failed)


def test_a_consumer_pinned_to_another_device_is_refused():
    tm = TM({"a": {"ok": True, "path": PHOTO}})
    b = TaskSpec(id="b", capability="files.stat", parameters={"path": ref("a")}, preferred_device="laptop")
    out = go([snap(), b], tm)
    assert "b" not in tm.ran and "b" in set(out.failed)
