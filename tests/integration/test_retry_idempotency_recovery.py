"""Retry with backoff, idempotency, graceful shutdown + restart recovery."""

import asyncio
import dataclasses

import pytest
from rig import FakeSecurity, device_sends, fake_device, frame_dict, rig, spec  # noqa: F401

from pai.common.enums.permission import Origin
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.dag_scheduler import DAGScheduler
from pai.tasks.models import TaskRetryPolicy, TaskStatus, TaskType


def ctx(request_id=None):
    c = ExecutionContext(user_id="u", session_id="s", origin=Origin.USER_DIRECT)
    if request_id:
        c.request_id = request_id
    return c


class Device:
    """Scriptable device: records invokes; `behave(n, frame)` decides each reply."""

    def __init__(self, rig, behave):
        self.rig, self.behave, self.invokes, self.stop = rig, behave, [], asyncio.Event()
        self.task = asyncio.create_task(fake_device(rig, self.handle, self.stop))

    async def handle(self, frame):
        f = frame_dict(frame)
        if f["type"] == "control":
            await device_sends(
                self.rig, type="control_ack", request_id=f["request_id"], operation=f["operation"], status="success"
            )
            return
        if f["type"] != "invoke":
            return
        self.invokes.append(f)
        await self.behave(len(self.invokes), f)

    async def close(self):
        self.stop.set()
        await self.task


async def ok(rig, f):
    await device_sends(rig, type="result", request_id=f["request_id"], result={"ok": 1})


async def bad(rig, f):
    await device_sends(rig, type="result", request_id=f["request_id"], success=False, error="busy")


async def test_transient_failures_are_retried_with_same_idempotency_key(rig):
    async def behave(n, f):
        await (bad if n <= 2 else ok)(rig, f)

    dev = Device(rig, lambda n, f: behave(n, f))
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=3, base_delay_seconds=0.01))
    dag = DAGScheduler(event_bus=rig.bus, task_manager=tm)
    out = await asyncio.wait_for(dag.execute([spec("a")], ctx()), 10)
    await asyncio.sleep(0.2)
    await dev.close()

    assert out.status == "completed"
    assert len(dev.invokes) == 3
    assert len({f["idempotency_key"] for f in dev.invokes}) == 1  # device can de-dupe
    assert [f["attempt"] for f in dev.invokes] == [0, 1, 2]
    names = [n for n, _ in rig.events]
    assert names.count("task.retrying") == 2 and "task.failed" not in names  # retries aren't failures


async def test_gives_up_after_budget_and_announces_failure_once(rig):
    dev = Device(rig, lambda n, f: bad(rig, f))
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=2, base_delay_seconds=0.01))
    out = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a")], ctx()), 10)
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "failed" and len(dev.invokes) == 3  # 1 + 2 retries
    assert [n for n, _ in rig.events].count("task.failed") == 1


async def test_user_can_retry_a_failed_task(rig):
    dev = Device(rig, lambda n, f: (bad if n == 1 else ok)(rig, f))
    c = ctx()
    out = await asyncio.wait_for(rig.dag.execute([spec("a")], c), 10)  # default budget 0 -> fails
    assert out.status == "failed"
    task = (await rig.tm.list(status=TaskStatus.FAILED))[0]
    await rig.tm.retry(task.id)
    for _ in range(40):
        await asyncio.sleep(0.05)
        if (await rig.tm.get(task.id)).status == TaskStatus.COMPLETED:
            break
    await dev.close()
    assert (await rig.tm.get(task.id)).status == TaskStatus.COMPLETED and len(dev.invokes) == 2


async def test_authorization_failures_are_never_retried(rig):
    dev = Device(rig, lambda n, f: ok(rig, f))
    tm = await rig.make_tm(
        TaskRetryPolicy(default_max_retries=3, base_delay_seconds=0.01), security=FakeSecurity(reject_tokens=True)
    )
    out = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a")], ctx()), 10)
    await dev.close()
    assert out.status == "failed" and dev.invokes == []  # never reached the device
    assert [n for n, _ in rig.events].count("task.retrying") == 0


async def test_same_request_is_idempotent_no_duplicate_execution(rig):
    async def slow_ok(n, f):
        await asyncio.sleep(0.2)
        await ok(rig, f)

    dev = Device(rig, slow_ok)
    c = ctx("req-1")
    # same request driven twice concurrently (client retry / double submit)
    r1, r2 = await asyncio.wait_for(
        asyncio.gather(
            rig.dag.execute([spec("a")], c),
            DAGScheduler(event_bus=rig.bus, task_manager=rig.tm).execute([spec("a")], c),
        ),
        10,
    )
    # and once more after it finished
    r3 = await DAGScheduler(event_bus=rig.bus, task_manager=rig.tm).execute([spec("a")], c)
    await dev.close()
    assert len(dev.invokes) == 1
    assert r1.status == r2.status == r3.status == "completed"
    assert len(await rig.tm.list()) == 1


async def test_graceful_shutdown_keeps_tasks_recoverable_and_restart_finishes_them(rig):
    async def hang_then_ok(n, f):
        if n == 1:
            await asyncio.sleep(30)  # first attempt never answers (server stops first)
        else:
            await ok(rig, f)

    dev = Device(rig, hang_then_ok)
    tm1 = await rig.make_tm()
    run = asyncio.create_task(
        DAGScheduler(event_bus=rig.bus, task_manager=tm1).execute(
            [spec("a", kind=TaskType.LONG_RUNNING, capability="monitor.watch")], ctx("req-2")
        )
    )
    for _ in range(40):
        await asyncio.sleep(0.05)
        if await tm1.list(status=TaskStatus.RUNNING):
            break
    task_id = (await tm1.list(status=TaskStatus.RUNNING))[0].id
    first_key = (await tm1.get(task_id)).idempotency_key

    await tm1.shutdown()  # graceful stop mid-flight
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    saved = await rig.store.require(task_id)
    assert saved.status == TaskStatus.INITIALIZED and saved.recovery_count == 1  # NOT cancelled

    tm2 = await rig.make_tm()  # "server restarted": recover on init
    for _ in range(60):
        await asyncio.sleep(0.05)
        if (await tm2.get(task_id)).status == TaskStatus.COMPLETED:
            break
    await dev.close()

    done = await tm2.get(task_id)
    assert done.status == TaskStatus.COMPLETED
    assert len(dev.invokes) == 2
    assert {f["idempotency_key"] for f in dev.invokes} == {first_key}  # device can de-dupe the re-send
    assert dev.invokes[1]["attempt"] == 1
    assert "task.recovered" in [n for n, _ in rig.events]


async def test_crash_leaves_running_task_and_restart_requeues_it_but_never_reruns_finished(rig):
    dev = Device(rig, lambda n, f: ok(rig, f))
    c = ctx("req-3")
    await asyncio.wait_for(rig.dag.execute([spec("done")], c), 10)  # finished before the "crash"
    # simulate a crash mid-run: a task persisted as RUNNING with no live coroutine
    from pai.tasks.lifecycle import TaskLifecycle
    from pai.tasks.models import Task

    t = Task(
        name="x",
        type=TaskType.ONE_SHOT,
        capability="notification.send",
        user_id="u",
        session_id="s",
        device_id="dev-1",
        executor_id="device_executor",
        spec_id="crashed",
        idempotency_key="req-3:crashed",
    )
    await rig.store.create(t)
    TaskLifecycle.initialize(t)
    TaskLifecycle.queue(t)
    TaskLifecycle.start(t)
    await rig.store.save(t)

    tm2 = await rig.make_tm()
    for _ in range(40):
        await asyncio.sleep(0.05)
        if (await tm2.get(t.id)).status == TaskStatus.COMPLETED:
            break
    await dev.close()
    assert (await tm2.get(t.id)).status == TaskStatus.COMPLETED
    assert len(dev.invokes) == 2  # 'done' once (before), 'crashed' once (after) — 'done' not re-run


async def test_second_stage_task_with_the_same_id_is_executed_not_joined_to_the_first(rig):
    """Staged planning reuses the request id for stage 2, and the planner numbers tasks task_1.. in every
    plan. A stage-2 `task_1` must run on the device, not 'join' the finished stage-1 `task_1`."""
    dev = Device(rig, lambda n, f: ok(rig, f))
    c = ctx("req-staged")
    c2 = dataclasses.replace(c, stage=2)  # what the orchestrator hands the second stage
    s1 = await asyncio.wait_for(rig.dag.execute([spec("task_1")], c), 10)
    s2 = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=rig.tm).execute([spec("task_1")], c2), 10)
    await dev.close()
    assert s1.status == s2.status == "completed"
    assert len(dev.invokes) == 2, "stage 2 joined stage 1's task and never reached the device"


async def test_same_request_and_step_id_with_different_content_is_executed_not_joined(rig):
    """ISS-0146: the key is (request, step); a step with other parameters must run, not report the old result."""
    dev = Device(rig, lambda n, f: ok(rig, f))
    c = ctx("req-changed")
    a = spec("task_1")
    b = dataclasses.replace(a, parameters={**a.parameters, "changed": True})
    r1 = await asyncio.wait_for(rig.dag.execute([a], c), 10)
    r2 = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=rig.tm).execute([b], c), 10)
    r3 = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=rig.tm).execute([a], c), 10)  # same again
    await dev.close()
    assert r1.status == r2.status == r3.status == "completed"
    assert len(dev.invokes) == 2, "the changed step joined the old task, or the unchanged retry ran twice"


class SilentDevice:
    """A device that receives the invoke and never answers; records every frame it is sent."""

    def __init__(self, rig):
        self.rig, self.frames, self.stop = rig, [], asyncio.Event()
        self.task = asyncio.create_task(fake_device(rig, self.handle, self.stop))

    async def handle(self, frame):
        f = frame_dict(frame)
        self.frames.append(f)
        if f["type"] == "control":
            await device_sends(
                self.rig, type="control_ack", request_id=f["request_id"], operation=f["operation"], status="success"
            )

    async def close(self):
        self.stop.set()
        await self.task

    def ops(self):
        return [f["operation"] for f in self.frames if f["type"] == "control"]


async def test_a_timed_out_device_task_is_cancelled_on_the_device(rig):
    """The backend gives up after the timeout; the device must be told to stop, or a retry can repeat the action."""
    dev = SilentDevice(rig)
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=0, base_delay_seconds=0.01))
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a", timeout=0.3)], ctx()), 10
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "failed"
    assert [f["type"] for f in dev.frames].count("invoke") == 1
    assert "cancel" in dev.ops(), f"device was never told to stop; frames: {[f['type'] for f in dev.frames]}"


async def test_the_manager_deadline_runs_the_executor_cancel_before_giving_up(rig):
    tm = await rig.make_tm()
    told = []

    async def on_timeout():
        told.append(1)
        raise RuntimeError("a failing cancel must not hide the timeout")

    try:
        await tm._run_pausable("t", asyncio.sleep(5), 0.1, on_timeout=on_timeout)
        raise AssertionError("expected a timeout")
    except TimeoutError:
        pass
    assert told == [1]


async def _until_invoked(dev, n=1):
    for _ in range(100):
        if len(dev.invokes) >= n:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the device never received the invoke")


async def test_a_task_waiting_on_a_device_that_disconnects_fails_fast_not_at_its_timeout(rig):
    async def never(n, f):
        await asyncio.sleep(30)

    dev = Device(rig, never)
    rig.dev_exec.disconnect_grace_seconds = 0.1
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=0, base_delay_seconds=0.01))
    run = asyncio.create_task(DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a", timeout=60)], ctx()))
    await _until_invoked(dev)
    await rig.dm.detach_connection("dev-1")  # the socket dropped, nobody reconnects
    out = await asyncio.wait_for(run, 5)  # not 60 s (and not forever for long-running)
    await dev.close()
    assert out.status == "failed"
    task = (await rig.tm.list(status=TaskStatus.FAILED))[0]
    assert "disconnected" in (task.error or "").lower()


async def test_a_device_that_reconnects_within_the_grace_period_keeps_its_task(rig):
    async def answer_late(n, f):
        await asyncio.sleep(0.3)
        await ok(rig, f)

    dev = Device(rig, answer_late)
    rig.dev_exec.disconnect_grace_seconds = 2
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=0, base_delay_seconds=0.01))
    run = asyncio.create_task(DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a", timeout=60)], ctx()))
    await _until_invoked(dev)
    old = rig.dm._connections["dev-1"]
    await rig.dm.detach_connection("dev-1")
    rig.dm._connections["dev-1"] = old  # reconnected before the grace period ran out
    out = await asyncio.wait_for(run, 5)
    await dev.close()
    await rig.dev_exec.shutdown()  # cancels the grace watcher still counting down
    assert out.status == "completed"


async def test_two_concurrent_runs_of_the_same_key_create_and_execute_one_task(rig):
    """The key is checked, then the capability is resolved and authorized (awaits), then the task is created:
    a second run() arriving in that window used to pass the check too and run the action twice."""
    dev = Device(rig, lambda n, f: ok(rig, f))
    real_resolve = rig.tm.capability_resolver.resolve

    async def slow_resolve(*a, **k):
        await asyncio.sleep(0.1)  # the window between the check and the create
        return await real_resolve(*a, **k)

    rig.tm.capability_resolver.resolve = slow_resolve
    c = ctx("req-race")
    r1, r2 = await asyncio.wait_for(asyncio.gather(rig.tm.run(spec("a"), c), rig.tm.run(spec("a"), c)), 10)
    await asyncio.sleep(0.1)
    await dev.close()
    assert len(await rig.tm.list()) == 1
    assert len(dev.invokes) == 1
    assert r1.success and r2.success


async def test_a_task_routed_to_an_executor_that_does_not_exist_fails_at_once(rig):
    """'Executor not found' is a wiring error: retrying the same executor id 3 times with backoff cannot fix it."""
    from rig import FakeSelector

    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=3, base_delay_seconds=0.01))
    tm.device_selector = FakeSelector("ghost_executor")
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a", retry_count=3)], ctx()), 10
    )
    await asyncio.sleep(0.2)  # the bus delivers events asynchronously
    assert out.status == "failed"
    names = [n for n, _ in rig.events]
    assert "task.retrying" not in names and names.count("task.failed") == 1


def _store_refuses_final_writes(rig, status):
    """What the repository does when cancel() finalized the task between the executor's read and its save."""
    from pai.tasks.store import StaleTaskWrite

    real = rig.store.save
    rig.refused = 0

    async def save(task):
        if task.status == status:
            rig.refused += 1
            raise StaleTaskWrite(task.id)
        return await real(task)

    rig.store.save = save


async def test_a_result_that_arrives_after_the_task_was_cancelled_does_not_announce_completion(rig):
    dev = Device(rig, lambda n, f: ok(rig, f))
    _store_refuses_final_writes(rig, TaskStatus.COMPLETED)
    await asyncio.wait_for(rig.dag.execute([spec("a")], ctx()), 10)
    await asyncio.sleep(0.1)
    await dev.close()
    names = [n for n, _ in rig.events]
    assert "task.completed" not in names and "task.failed" not in names  # not turned into a failure either
    assert rig.refused == 1


async def test_a_failure_that_arrives_after_the_task_was_cancelled_is_not_retried_or_announced(rig):
    dev = Device(rig, lambda n, f: bad(rig, f))
    _store_refuses_final_writes(rig, TaskStatus.FAILED)
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=3, base_delay_seconds=0.01))
    await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a")], ctx()), 10)
    await asyncio.sleep(0.2)
    await dev.close()
    names = [n for n, _ in rig.events]
    assert len(dev.invokes) == 1 and "task.retrying" not in names and "task.failed" not in names
    assert rig.refused == 1  # handled once, not re-driven through the generic error path


async def test_a_rate_limit_waits_four_times_longer_before_the_retry(rig):
    async def behave(n, f):
        await (
            device_sends(
                rig, type="result", request_id=f["request_id"], success=False, error="HTTP 429 Too Many Requests"
            )
            if n == 1
            else ok(rig, f)
        )

    dev = Device(rig, behave)
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=2, base_delay_seconds=0.05, jitter=0.0))
    out = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a")], ctx()), 10)
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "completed" and len(dev.invokes) == 2
    retrying = [d for n, d in rig.events if n == "task.retrying"]
    assert len(retrying) == 1
    assert retrying[0]["retry"]["delay_seconds"] == pytest.approx(0.2)  # 0.05 * 4 (rate_limit)


async def test_an_input_error_is_not_retried_and_the_failure_class_is_kept_on_the_task(rig):
    dev = Device(
        rig,
        lambda n, f: device_sends(
            rig,
            type="result",
            request_id=f["request_id"],
            success=False,
            error="invalid parameter 'path': must be a string",
        ),
    )
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=3, base_delay_seconds=0.01))
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("a", retry_count=3)], ctx()), 10
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "failed" and len(dev.invokes) == 1  # budget 3, one attempt
    task = (await rig.tm.list(status=TaskStatus.FAILED))[0]
    assert task.failure_class == "invalid_input"
    assert "task.retrying" not in [n for n, _ in rig.events]


class _Attempts:
    def __init__(self, fail=False):
        self.rows, self.fail = [], fail

    async def record(self, values):
        if self.fail:
            raise RuntimeError("db down")
        self.rows.append(values)


async def test_every_attempt_of_a_retried_task_is_recorded_with_its_class_and_output(rig):
    async def behave(n, f):
        await (
            bad(rig, f)
            if n == 1
            else device_sends(rig, type="result", request_id=f["request_id"], result={"entries": ["/a"]})
        )

    dev = Device(rig, behave)
    tm = await rig.make_tm(TaskRetryPolicy(default_max_retries=2, base_delay_seconds=0.01, jitter=0.0))
    tm.attempt_repo = repo = _Attempts()
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("task_1")], ctx("req-att")), 10
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "completed"
    first, second = repo.rows
    assert (first["status"], first["attempt"], first["request_id"], first["spec_id"]) == (
        "failed",
        0,
        "req-att",
        "task_1",
    )
    assert first["failure_class"] == "executor_unavailable" and first["error"] == "busy" and first["output"] is None
    assert (second["status"], second["attempt"]) == ("completed", 1)
    assert second["output"] == {"entries": ["/a"]} and len(second["output_hash"]) == 64 and second["device_id"]


async def test_a_second_stage_attempt_is_filed_under_the_same_step_id(rig):
    dev = Device(rig, lambda n, f: ok(rig, f))
    rig.tm.attempt_repo = repo = _Attempts()
    c2 = dataclasses.replace(ctx("req-stg"), stage=2)
    await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=rig.tm).execute([spec("task_1")], c2), 10)
    await asyncio.sleep(0.1)
    await dev.close()
    assert (repo.rows[0]["request_id"], repo.rows[0]["spec_id"]) == ("req-stg", "task_1")


async def test_a_broken_attempt_store_never_fails_the_task(rig):
    dev = Device(rig, lambda n, f: ok(rig, f))
    rig.tm.attempt_repo = _Attempts(fail=True)
    out = await asyncio.wait_for(rig.dag.execute([spec("task_1")], ctx()), 10)
    await asyncio.sleep(0.1)
    await dev.close()
    assert out.status == "completed"


def _contract(capability="notification.send", **k):
    from rig import FakeResolver

    return FakeResolver(contracts_by_capability={capability: k})


async def test_a_result_that_breaks_a_postcondition_fails_the_task_and_is_not_retried(rig):
    dev = Device(rig, lambda n, f: device_sends(rig, type="result", request_id=f["request_id"], result={"entries": []}))
    tm = await rig.make_tm(
        TaskRetryPolicy(default_max_retries=3, base_delay_seconds=0.01),
        resolver=_contract(
            postconditions=[{"type": "not_empty", "path": "/entries", "message": "The folder listing came back empty"}]
        ),
    )
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("task_1", retry_count=3)], ctx("req-v")), 10
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "failed" and len(dev.invokes) == 1  # success from the device, still not retried
    task = (await rig.tm.list(status=TaskStatus.FAILED))[0]
    assert task.failure_class == "verification_failed" and "The folder listing came back empty" in task.error
    assert task.error.startswith("Verification failed")


async def test_a_result_that_meets_its_postconditions_completes_normally(rig):
    dev = Device(
        rig, lambda n, f: device_sends(rig, type="result", request_id=f["request_id"], result={"entries": ["/a"]})
    )
    tm = await rig.make_tm(resolver=_contract(postconditions=[{"type": "min_items", "path": "/entries", "n": 1}]))
    out = await asyncio.wait_for(DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("task_1")], ctx()), 10)
    await asyncio.sleep(0.1)
    await dev.close()
    assert out.status == "completed"


@pytest.mark.parametrize(
    ("capability", "declared"),
    [
        ("files.mkdir", "irreversible"),  # the plugin's own word can only make it stricter
        ("files.delete", None),
        ("notifications.send", None),
        ("somebody.elses", "none"),  # a plugin's word does not make an unknown action safe
    ],
)
async def test_an_irreversible_action_is_not_re_sent_after_an_unknown_outcome(rig, capability, declared):
    dev = SilentDevice(rig)  # receives the call, never answers: a timeout
    tm = await rig.make_tm(
        TaskRetryPolicy(default_max_retries=3, base_delay_seconds=0.01, jitter=0.0),
        resolver=_contract(capability, sideEffects=declared),
    )
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute(
            [spec("task_1", timeout=0.3, retry_count=3, capability=capability)], ctx()
        ),
        10,
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "failed"
    assert [f["type"] for f in dev.frames].count("invoke") == 1  # sent once, never again
    task = (await rig.tm.list(status=TaskStatus.FAILED))[0]
    assert "not retried automatically" in task.error and task.failure_class == "timeout"
    assert "task.retrying" not in [n for n, _ in rig.events]


@pytest.mark.parametrize("side_effects", [None, "idempotent", "none", "reversible"])
async def test_every_other_kind_of_action_is_still_retried_after_a_timeout(rig, side_effects):
    async def behave(n, f):
        if n >= 2:
            await ok(rig, f)  # the second attempt answers

    dev = Device(rig, behave)
    tm = await rig.make_tm(
        TaskRetryPolicy(default_max_retries=2, base_delay_seconds=0.01, jitter=0.0),
        resolver=_contract("files.mkdir", sideEffects=side_effects) if side_effects else None,
    )
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute(
            [spec("task_1", timeout=0.3, retry_count=2, capability="files.mkdir")], ctx()
        ),
        10,
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "completed" and len(dev.invokes) == 2


class _Gauge:
    """Counts how many invokes the device holds at the same moment."""

    def __init__(self):
        self.now, self.peak = 0, 0


def _gauged(rig, gauge, hold=0.15):
    async def behave(n, f):
        gauge.now += 1
        gauge.peak = max(gauge.peak, gauge.now)
        await asyncio.sleep(hold)
        gauge.now -= 1
        await ok(rig, f)

    return Device(rig, behave)


async def test_a_device_never_holds_more_one_shot_calls_than_its_cap(rig):
    gauge = _Gauge()
    dev = _gauged(rig, gauge)
    rig.dev_exec.max_in_flight_per_device = 2
    tm = await rig.make_tm()
    specs = [spec(f"t{i}") for i in range(6)]
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm, max_concurrency=6).execute(specs, ctx()), 20
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "completed" and len(dev.invokes) == 6  # all of them ran ...
    assert gauge.peak == 2  # ... two at a time


async def test_without_a_cap_nothing_is_held_back(rig):
    gauge = _Gauge()
    dev = _gauged(rig, gauge)
    rig.dev_exec.max_in_flight_per_device = 0  # 0 = no limit
    tm = await rig.make_tm()
    specs = [spec(f"t{i}") for i in range(5)]
    await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm, max_concurrency=5).execute(specs, ctx()), 20
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert gauge.peak == 5


async def test_long_running_tasks_do_not_use_up_the_one_shot_slots(rig):
    gauge = _Gauge()
    dev = _gauged(rig, gauge, hold=0.2)
    rig.dev_exec.max_in_flight_per_device = 1
    tm = await rig.make_tm()
    specs = [spec("watch", kind=TaskType.LONG_RUNNING, capability="monitor.watch"), spec("a"), spec("b")]
    await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm, max_concurrency=3).execute(specs, ctx()), 20
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert (
        len(dev.invokes) == 3 and gauge.peak == 2
    )  # the watch plus ONE one-shot at a time (cap 1 applies to one-shots)


async def test_a_task_cancelled_while_it_waits_for_a_slot_does_not_leak_the_slot(rig):
    gauge = _Gauge()
    dev = _gauged(rig, gauge, hold=0.3)
    rig.dev_exec.max_in_flight_per_device = 1
    tm = await rig.make_tm()
    first = asyncio.create_task(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("t_first")], ctx("r-first"))
    )
    await asyncio.sleep(0.1)
    waiting = asyncio.create_task(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("t_wait")], ctx("r-wait"))
    )
    await asyncio.sleep(0.1)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    await asyncio.wait_for(first, 10)
    out = await asyncio.wait_for(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec("t_after")], ctx("r-after")), 10
    )
    await asyncio.sleep(0.2)
    await dev.close()
    assert out.status == "completed"  # the slot came back: the next call was not stuck behind a ghost


def test_the_cap_comes_from_executor_config_and_defaults_to_ten_per_device():
    import types

    from pai.config.models.executor import ExecutorConfig
    from pai.executors.scheduler import ExecutorScheduler

    def cap_for(cfg):
        dev = types.SimpleNamespace(max_in_flight_per_device=-1)
        mgr = types.SimpleNamespace(config=cfg, get=lambda name: dev if name == "device_executor" else None)
        sched = ExecutorScheduler.__new__(ExecutorScheduler)
        sched.manager = mgr
        sched._apply_executor_limits()
        return dev.max_in_flight_per_device

    assert cap_for(ExecutorConfig()) == 10
    assert cap_for(ExecutorConfig(max_concurrent_tasks=3)) == 3
    assert cap_for(ExecutorConfig(max_concurrent_tasks=0)) == 0  # 0 = no limit
    assert cap_for(ExecutorConfig(max_concurrent_tasks=8, allow_parallel_execution=False)) == 1


# ---------------------------------------------------------------- a second device to move to


class _TwoDevices:
    """dev-1 (the rig's) plus dev-2, both offering the capability; the selector takes the first target it is offered."""

    def __init__(self, rig):
        from types import SimpleNamespace

        from rig import FakeWS

        from pai.common.enums.device import DeviceArchitecture, DevicePlatform, DeviceType
        from pai.devices.models import DeviceInfo
        from pai.devices.websocket import WebSocketDeviceConnection

        self.rig, self.ws2, self.invokes, self.stop = rig, FakeWS(), [], asyncio.Event()
        self.conn2 = WebSocketDeviceConnection("dev-2", self.ws2)
        self.info = DeviceInfo(
            id="dev-2",
            name="tablet",
            app_version="1",
            runtime_version="1",
            user_id="u",
            platform=next(iter(DevicePlatform)),
            architecture=next(iter(DeviceArchitecture)),
            device_type=next(iter(DeviceType)),
        )
        self.SimpleNamespace = SimpleNamespace

    async def start(self, answers=True):
        from rig import fake_device

        await self.conn2.connect()
        await self.rig.dm.registry.register(self.info)
        self.rig.dm._connections["dev-2"] = self.conn2
        self.task = asyncio.create_task(
            fake_device(self.SimpleNamespace(ws=self.ws2), self._handle(answers), self.stop)
        )

    def _handle(self, answers):
        async def handle(frame):
            from pai.api.routes.devices import dispatch_device_frame
            from pai.devices.models import DeviceFrame

            f = frame_dict(frame)
            if f["type"] != "invoke":
                return
            self.invokes.append(f)
            if answers:
                ctx = self.SimpleNamespace(
                    orchestrator=self.SimpleNamespace(
                        device_manager=self.rig.dm, executor_manager=self.rig.em, task_manager=self.rig.tm
                    )
                )
                await dispatch_device_frame(
                    DeviceFrame(type="result", request_id=f["request_id"], result={"from": "dev-2"}),
                    device_id="dev-2",
                    context=ctx,
                    websocket=self.ws2,
                )

        return handle

    async def close(self):
        self.stop.set()
        await self.task


def _targets(*ids):
    from rig import CapabilityTarget

    return [
        CapabilityTarget(
            capability="notification.send",
            plugin_id="p1",
            device_id=d,
            executor_id="device_executor",
            device_type="android",
            requires_device=True,
        )
        for d in ids
    ]


class _Offers:
    """Resolver that offers the capability on the given devices; selector that takes the first one offered."""

    def __init__(self, base, *ids):
        self.base, self.ids = base, ids

    def is_initialized(self):
        return True

    async def resolve(self, spec, user_id):
        r = await self.base.resolve(spec, user_id)
        r.targets = _targets(*self.ids)
        return r


class _FirstTarget:
    def is_initialized(self):
        return True

    async def select(self, **kw):
        return kw["targets"][0]


async def _lose_dev1_when_called(rig, dev1):
    """dev-1 takes the call and then its connection drops for good (no grace period)."""
    for _ in range(100):
        if dev1.invokes:
            break
        await asyncio.sleep(0.02)
    await rig.dm.detach_connection("dev-1")


async def _scenario(rig, *, spec_, security=None, answers=True, retries=3):
    from rig import FakeResolver

    rig.dev_exec.disconnect_grace_seconds = 0.05
    dev1 = Device(rig, lambda n, f: asyncio.sleep(30))
    two = _TwoDevices(rig)
    await two.start(answers)
    tm = await rig.make_tm(
        TaskRetryPolicy(default_max_retries=retries, base_delay_seconds=0.01, jitter=0.0),
        security=security,
        resolver=_Offers(FakeResolver(), "dev-1", "dev-2"),
    )
    tm.device_selector = _FirstTarget()
    run = asyncio.create_task(DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec_], ctx("r-move")))
    await _lose_dev1_when_called(rig, dev1)
    out = await asyncio.wait_for(run, 15)
    await asyncio.sleep(0.1)
    task = (await tm.list())[0]
    await dev1.close()
    await two.close()
    return out, task, dev1, two


async def test_a_task_whose_device_vanished_moves_to_another_capable_device_and_completes(rig):
    out, task, dev1, two = await _scenario(
        rig, spec_=spec("task_1", timeout=20, retry_count=3, capability="files.mkdir")
    )
    assert out.status == "completed" and task.status == TaskStatus.COMPLETED
    assert len(dev1.invokes) == 1 and len(two.invokes) == 1  # tried dev-1 once, finished on dev-2
    assert task.device_id == "dev-2" and task.metadata["tried_devices"] == ["dev-1"]
    assert "task.device_changed" in [n for n, _ in rig.events]


async def test_a_task_the_user_pinned_to_a_device_is_never_moved(rig):
    from pai.planning.models import TaskSpec

    pinned = TaskSpec(
        id="task_1",
        name="t",
        input="",
        type=TaskType.ONE_SHOT,
        capability="notification.send",
        timeout=20,
        retry_count=2,
        preferred_device="dev-1",
    )
    out, task, _dev1, two = await _scenario(rig, spec_=pinned, retries=2)
    assert two.invokes == [] and task.device_id == "dev-1"  # waited for / failed on ITS device
    assert out.status == "failed" and task.metadata.get("device_pinned") is True


async def test_a_task_is_not_moved_when_the_other_device_would_need_a_new_approval(rig):
    from rig import FakeSecurity

    from pai.security.authorization.decision import AuthorizationDecision, DecisionEffect

    class AsksOnDev2(FakeSecurity):
        async def authorize_task(self, task, approved=False):
            if task.device_id == "dev-2":
                return AuthorizationDecision(DecisionEffect.APPROVAL_REQUIRED, "needs approval", "r", tokens=[])
            return await super().authorize_task(task, approved)

    out, task, _dev1, two = await _scenario(
        rig, spec_=spec("task_1", timeout=20, retry_count=2), security=AsksOnDev2(), retries=2
    )
    assert two.invokes == [] and task.device_id == "dev-1"  # no silent move past a consent decision
    assert out.status == "failed"


async def test_a_task_with_no_other_capable_device_keeps_retrying_where_it_was(rig):
    from rig import FakeResolver

    rig.dev_exec.disconnect_grace_seconds = 0.05
    dev1 = Device(rig, lambda n, f: asyncio.sleep(30))
    tm = await rig.make_tm(
        TaskRetryPolicy(default_max_retries=2, base_delay_seconds=0.01, jitter=0.0),
        resolver=_Offers(FakeResolver(), "dev-1"),
    )
    tm.device_selector = _FirstTarget()
    run = asyncio.create_task(
        DAGScheduler(event_bus=rig.bus, task_manager=tm).execute(
            [spec("task_1", timeout=20, retry_count=2)], ctx("r-solo")
        )
    )
    await _lose_dev1_when_called(rig, dev1)
    out = await asyncio.wait_for(run, 15)
    task = (await tm.list())[0]
    await dev1.close()
    assert (
        out.status == "failed" and task.device_id == "dev-1" and "task.device_changed" not in [n for n, _ in rig.events]
    )


# ---------------------------------------------------------------- recovery waits for the device


async def _interrupted_on_dev1(rig):
    """A task whose call reached dev-1, then the server stops (graceful): INITIALIZED + recoverable, as after a restart."""

    async def never(n, f):
        await asyncio.sleep(30)

    dev = Device(rig, never)
    tm1 = await rig.make_tm()
    run = asyncio.create_task(
        DAGScheduler(event_bus=rig.bus, task_manager=tm1).execute(
            [spec("a", kind=TaskType.LONG_RUNNING, capability="monitor.watch")], ctx("req-wait")
        )
    )
    for _ in range(60):
        await asyncio.sleep(0.05)
        if await tm1.list(status=TaskStatus.RUNNING):
            break
    task_id = (await tm1.list(status=TaskStatus.RUNNING))[0].id
    await tm1.shutdown()
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    await dev.close()
    return task_id


async def test_a_recovered_task_waits_for_its_device_instead_of_being_sent_into_a_dead_connection(rig):
    task_id = await _interrupted_on_dev1(rig)
    conn = rig.dm._connections.pop("dev-1")  # the device is NOT back when the server starts
    dev = Device(rig, lambda n, f: ok(rig, f))
    tm2 = await rig.make_tm()
    rig.dm.on_connect(tm2.device_connected)  # what the app context wires
    await asyncio.sleep(0.5)
    assert dev.invokes == []  # nothing was sent while the device was away
    held = await tm2.get(task_id)
    assert held.status == TaskStatus.INITIALIZED and held.retry_count == 0  # and no retry budget was burned

    await rig.dm.attach_connection("dev-1", conn)  # the device reconnects
    for _ in range(80):
        await asyncio.sleep(0.05)
        if (await tm2.get(task_id)).status == TaskStatus.COMPLETED:
            break
    await dev.close()
    assert (await tm2.get(task_id)).status == TaskStatus.COMPLETED and len(dev.invokes) == 1


async def test_a_device_that_never_comes_back_is_tried_anyway_after_the_wait(rig):
    import time

    task_id = await _interrupted_on_dev1(rig)
    rig.dm._connections.pop("dev-1")
    tm2 = await rig.make_tm()
    tm2.recovery_device_wait_seconds = 0.4
    t0 = time.monotonic()
    await tm2._wait_for_task_device(task_id)  # nobody connects: it gives up waiting by itself
    waited = time.monotonic() - t0
    assert 0.3 <= waited < 3, waited  # after the patience: not at once, not never
    assert tm2._awaiting_device == {}  # and leaves nothing registered behind


async def test_a_connection_that_arrives_while_the_task_starts_waiting_is_not_missed(rig):
    task_id = await _interrupted_on_dev1(rig)
    rig.dm._connections.pop("dev-1")
    tm2 = await rig.make_tm()
    tm2.recovery_device_wait_seconds = 30
    waiter = asyncio.create_task(tm2._wait_for_task_device(task_id))
    await asyncio.sleep(0.1)
    assert "dev-1" in tm2._awaiting_device  # it is waiting
    tm2.device_connected("dev-1")
    await asyncio.wait_for(waiter, 2)  # released at once, not after 30 s
    assert tm2._awaiting_device == {}


async def test_a_task_cancelled_while_it_waits_is_never_sent_when_the_device_returns(rig):
    task_id = await _interrupted_on_dev1(rig)
    conn = rig.dm._connections.pop("dev-1")
    dev = Device(rig, lambda n, f: ok(rig, f))
    tm2 = await rig.make_tm()
    rig.dm.on_connect(tm2.device_connected)
    await asyncio.sleep(0.3)
    await tm2.cancel(task_id)
    await rig.dm.attach_connection("dev-1", conn)
    await asyncio.sleep(0.5)
    await dev.close()
    assert dev.invokes == [] and (await tm2.get(task_id)).status == TaskStatus.CANCELLED


async def test_a_recovered_task_whose_device_is_connected_is_sent_at_once(rig):
    task_id = await _interrupted_on_dev1(rig)  # dev-1 stays connected
    dev = Device(rig, lambda n, f: ok(rig, f))
    tm2 = await rig.make_tm()
    for _ in range(60):
        await asyncio.sleep(0.05)
        if (await tm2.get(task_id)).status == TaskStatus.COMPLETED:
            break
    await dev.close()
    assert (await tm2.get(task_id)).status == TaskStatus.COMPLETED and len(dev.invokes) == 1


async def test_a_gpu_capability_asks_the_selector_for_a_gpu_and_others_do_not(rig):
    from types import SimpleNamespace

    seen = []

    class Spy:
        def is_initialized(self):
            return True

        async def select(self, **kw):
            seen.append(sorted(k for k in kw if k == "needs_gpu"))
            from rig import CapabilityTarget

            return CapabilityTarget(
                capability=kw["capability"],
                plugin_id="p1",
                device_id="dev-1",
                executor_id="device_executor",
                device_type="android",
                requires_device=True,
            )

    from rig import FakeResolver

    for with_gpu in (True, False):

        class R(FakeResolver):
            gpu = with_gpu

            async def resolve(self, spec, user_id):
                r = await super().resolve(spec, user_id)
                cap = SimpleNamespace(
                    retryable=True, controls=None, postconditions=[], sideEffects=None, needsGpu=self.gpu
                )
                r.plugin_manifest = SimpleNamespace(get_capability=lambda c: cap)
                return r

        dev = Device(rig, lambda n, f: ok(rig, f))
        tm = await rig.make_tm(resolver=R())
        tm.device_selector = Spy()
        await asyncio.wait_for(
            DAGScheduler(event_bus=rig.bus, task_manager=tm).execute([spec(f"t{with_gpu}")], ctx(f"r{with_gpu}")), 10
        )
        await asyncio.sleep(0.1)
        await dev.close()
    assert seen == [["needs_gpu"], []]


# ---------------------------------------------------------------- an approval does not survive a restart


class _AsksFirst:
    """Authorization that always wants the user's approval (like a high-risk capability)."""

    def __init__(self):
        from rig import FakeSecurity

        self._base = FakeSecurity()

    def is_initialized(self):
        return True

    async def authorize(self, **kw):
        from pai.security.authorization.decision import AuthorizationDecision, DecisionEffect

        return AuthorizationDecision(
            DecisionEffect.APPROVAL_REQUIRED, "needs approval", "r", tokens=[], confirmation_reason="Allow it?"
        )

    async def authorize_task(self, task, approved=False):
        return await self._base.authorize_task(task, approved)

    def verify_task_tokens(self, task): ...
    def audit_execution_started(self, **kw): ...
    def audit_execution_completed(self, **kw): ...
    def audit_execution_failed(self, **kw): ...


async def _wait_for(predicate, tries=100):
    for _ in range(tries):
        if await predicate():
            return True
        await asyncio.sleep(0.05)
    return False


async def test_a_task_approved_before_a_restart_asks_again_and_is_not_sent_without_a_new_approval(rig):
    never_answers = Device(rig, lambda n, f: asyncio.sleep(30))
    tm1 = await rig.make_tm(security=_AsksFirst())
    run = asyncio.create_task(
        DAGScheduler(event_bus=rig.bus, task_manager=tm1).execute(
            [spec("a", kind=TaskType.LONG_RUNNING, capability="monitor.watch")], ctx("req-appr")
        )
    )
    assert await _wait_for(lambda: _has(tm1, TaskStatus.PAUSED))  # it asks first ...
    task_id = (await tm1.list(status=TaskStatus.PAUSED))[0].id
    await tm1.resume(task_id)  # ... the user approves ...
    assert await _wait_for(lambda: _sent(never_answers))  # ... and it reaches the device
    assert len(never_answers.invokes) == 1
    await tm1.shutdown()
    run.cancel()  # the server stops mid-flight
    await asyncio.gather(run, return_exceptions=True)
    await never_answers.close()

    after = Device(rig, lambda n, f: ok(rig, f))
    tm2 = await rig.make_tm(security=_AsksFirst())  # a new process recovers the task
    assert await _wait_for(lambda: _has(tm2, TaskStatus.PAUSED))
    held = await tm2.get(task_id)
    assert held.status == TaskStatus.PAUSED and held.requires_confirmation  # it asks AGAIN
    await asyncio.sleep(0.3)
    assert after.invokes == []  # nothing was sent on the old approval
    await tm2.resume(task_id)  # only a new approval lets it through
    assert await _wait_for(lambda: _done(tm2, task_id))
    await after.close()
    assert len(after.invokes) == 1


async def _sent(device):
    return bool(device.invokes)


async def _has(tm, status):
    return bool(await tm.list(status=status))


async def _done(tm, task_id):
    return (await tm.get(task_id)).status == TaskStatus.COMPLETED
