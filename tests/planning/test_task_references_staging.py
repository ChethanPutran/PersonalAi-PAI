"""Task references, Phase 3: copying a file to the device a task runs on (transfer/staging.py, DAGScheduler)."""

import asyncio
import uuid

import pytest

from pai.orchestration.execution_context import ExecutionContext
from pai.planning.artifacts import FILE_REFS_KEY
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.models import TaskResult
from pai.transfer.staging import FileStager, StagingError

PHOTO = "/data/cache/IMG_1.jpg"


def ref(task):
    return {"$ref": {"task": task}}


class Svc:
    """TransferService stand-in: each transfer finishes after `polls` reads with the given outcome."""

    def __init__(self, status="done", saved_as="/home/me/PAI Transfers/IMG_1.jpg", polls=1):
        self.status, self.saved_as, self.left, self.cancelled = status, saved_as, polls, []

    def get(self, user_id, tid):
        self.left -= 1
        st = "downloading" if self.left > 0 else self.status
        return {
            "id": tid,
            "status": st,
            "saved_as": self.saved_as if st == "done" else None,
            "error": "disk full" if st == "failed" else None,
        }

    async def cancel(self, user_id, tid):
        self.cancelled.append(tid)


class Runner:
    def __init__(self, ok=True):
        self.ran, self.ok = [], ok

    async def __call__(self, spec, context, wait=True):
        self.ran.append(spec)
        return TaskResult(
            task_id="t",
            success=self.ok,
            output={"id": "xfer_1"} if self.ok else None,
            error=None if self.ok else "declined by the user",
        )


CTX = ExecutionContext(user_id="u", session_id="s")


def spec(**kw):
    return TaskSpec(
        id="b",
        capability="files.stat",
        parameters={"path": PHOTO, "x": 1},
        metadata={FILE_REFS_KEY: {"path": "phone"}},
        **kw,
    )


def stage(svc, runner, target="laptop"):
    st = FileStager(service=svc, run_task=runner, poll_seconds=0.001, max_wait_seconds=1)
    return asyncio.run(st.stage(spec(), target, CTX))


def test_the_file_is_copied_with_a_real_transfer_task_and_the_new_path_is_used():
    runner = Runner()
    out = stage(Svc(polls=3), runner)
    assert out.parameters == {"path": "/home/me/PAI Transfers/IMG_1.jpg", "x": 1}
    assert out.metadata[FILE_REFS_KEY] == {"path": "laptop"}
    (send,) = runner.ran
    assert send.capability == "transfer.send"  # goes through approval, authorization and audit
    assert send.parameters == {"path": PHOTO, "from_device": "phone", "to_device": "laptop"}


def test_a_file_already_on_the_target_is_not_copied():
    runner = Runner()
    st = FileStager(service=Svc(), run_task=runner)
    out = asyncio.run(st.stage(spec(), "phone", CTX))
    assert runner.ran == [] and out.parameters["path"] == PHOTO


@pytest.mark.parametrize(
    "svc,runner,text",
    [
        (Svc(status="failed"), Runner(), "disk full"),
        (Svc(status="cancelled"), Runner(), "cancelled"),
        (Svc(), Runner(ok=False), "declined"),
    ],
)
def test_a_copy_that_does_not_happen_fails_the_task_with_a_plain_reason(svc, runner, text):
    with pytest.raises(StagingError, match=text):
        stage(svc, runner)


def test_a_copy_that_takes_too_long_is_cancelled():
    svc = Svc(polls=10**9)
    with pytest.raises(StagingError, match="too long"):
        stage(svc, Runner())
    assert svc.cancelled


# ---------------------------------------------------------------- scheduler


class Bus:
    async def publish(self, *a, **k):
        pass


class TM:
    def __init__(self):
        self.ran = {}

    def is_initialized(self):
        return True

    async def run(self, s, context, wait=True):
        self.ran[s.id] = s
        out = {"ok": True, "path": PHOTO} if s.id == "a" else {}
        return TaskResult(task_id=str(uuid.uuid4()), success=True, output=out, device_id="phone")


def go(staging, **b):
    dag = DAGScheduler(event_bus=Bus(), task_manager=(tm := TM()))
    dag.task_references, dag.file_staging = True, staging
    specs = [
        TaskSpec(id="a", capability="camera.capture", parameters={}),
        TaskSpec(id="b", capability="files.stat", parameters={"path": ref("a")}, **b),
    ]
    return asyncio.run(asyncio.wait_for(dag.execute(specs, CTX), timeout=5)), tm


def test_with_staging_on_a_task_pinned_elsewhere_runs_and_the_manager_copies_the_file():
    out, tm = go(True, preferred_device="laptop")
    assert out.status == "completed"
    assert tm.ran["b"].preferred_device == "laptop" and tm.ran["b"].metadata[FILE_REFS_KEY] == {"path": "phone"}


def test_with_staging_off_it_is_still_refused():
    out, tm = go(False, preferred_device="laptop")
    assert "b" not in tm.ran and "b" in set(out.failed)


def test_a_server_side_task_gets_the_file_through_transfer_stage():
    runner = Runner()
    st = FileStager(service=Svc(saved_as="art_0123456789abcdef"), run_task=runner, poll_seconds=0.001)
    out = asyncio.run(st.stage(spec(), "self", CTX))
    assert out.parameters["path"] == "art_0123456789abcdef"
    (send,) = runner.ran
    assert send.capability == "transfer.stage" and send.parameters == {"path": PHOTO, "from_device": "phone"}
