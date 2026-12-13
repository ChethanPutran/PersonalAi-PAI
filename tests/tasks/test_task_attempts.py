"""Attempt records: what one finished attempt of a task keeps (pure builder + repository)."""

import json

import pytest

from pai.storage.repositories.task_attempt import TaskAttemptRepository
from pai.tasks.attempts import MAX_OUTPUT_BYTES, attempt_values, request_id_of
from pai.tasks.failure import classify_failure
from pai.tasks.models import Task, TaskResult, TaskType


def task(key="req-1:task_1", **kw):
    t = Task(name="x", type=TaskType.ONE_SHOT, capability="files.read", user_id="u1", idempotency_key=key, **kw)
    return t


def res(output=None, error=None, ok=True):
    return TaskResult(task_id="x", success=ok, output=output, error=error)


@pytest.mark.parametrize(
    "key,req,spec",
    [
        ("req-1:task_1", "req-1", "task_1"),
        ("req-1:s2:task_1", "req-1", "task_1"),  # a later stage's step is still step task_1
        ("req-1:sam", "req-1", "sam"),  # 's' + letters is a step id, not a stage
    ],
)
def test_request_and_step_ids_come_from_the_idempotency_key(key, req, spec):
    v = attempt_values(task(key), res({"a": 1}), "completed")
    assert (v["request_id"], v["spec_id"]) == (req, spec) and request_id_of(task(key)) == req
    assert v["stage"] == (2 if ":s2:" in key else 1)


@pytest.mark.parametrize("key", [None, "no-colon", "schedule:abc:2026-12-12T00:00:00"])
def test_tasks_that_did_not_come_from_a_plan_are_not_recorded(key):
    assert attempt_values(task(key), res({"a": 1}), "completed") is None


def test_the_output_is_kept_with_a_stable_hash_and_size():
    a = attempt_values(task(), res({"b": 2, "a": 1}), "completed")
    b = attempt_values(task(), res({"a": 1, "b": 2}), "completed")
    assert a["output"] == {"b": 2, "a": 1} and a["output_hash"] == b["output_hash"] and len(a["output_hash"]) == 64
    assert a["output_bytes"] == len(json.dumps({"a": 1, "b": 2}, sort_keys=True)) and not a["output_truncated"]


def test_an_output_over_the_cap_is_dropped_but_its_hash_and_size_stay():
    v = attempt_values(task(), res({"blob": "x" * (MAX_OUTPUT_BYTES + 10)}), "completed")
    assert (
        v["output"] is None
        and v["output_truncated"] is True
        and v["output_hash"]
        and v["output_bytes"] > MAX_OUTPUT_BYTES
    )


def test_a_failed_attempt_keeps_the_class_the_error_and_that_it_may_have_run():
    t = task()
    t.error = "Task timed out after 10 seconds"
    v = attempt_values(t, res(error="x", ok=False), "failed", classify_failure("timed out", timed_out=True))
    assert v["status"] == "failed" and v["failure_class"] == "timeout" and v["may_have_run"] is True
    assert v["error"] == "Task timed out after 10 seconds" and v["output"] is None and v["output_hash"] is None


@pytest.mark.asyncio
async def test_the_repository_keeps_attempts_in_order_and_isolates_users(session_factory):
    repo = TaskAttemptRepository(session_factory)
    t = task()
    await repo.record(attempt_values(t, res(error="busy", ok=False), "failed", classify_failure("busy")))
    t.retry_count = 1
    await repo.record(attempt_values(t, res({"entries": ["/a"]}), "completed"))
    mine = await repo.for_task(t.id, user_id="u1")
    assert [(a["attempt"], a["status"]) for a in mine] == [(0, "failed"), (1, "completed")]
    assert mine[1]["output"] == {"entries": ["/a"]}
    assert await repo.for_task(t.id, user_id="someone-else") == []
    listing = await repo.for_request("req-1", user_id="u1")
    assert len(listing) == 2 and "output" not in listing[0]  # a listing does not carry the payloads


@pytest.mark.asyncio
async def test_reusable_outputs_are_the_newest_completed_attempt_per_step_and_skip_oversize_ones(session_factory):
    repo = TaskAttemptRepository(session_factory)
    a, b, c = task("req-9:task_1"), task("req-9:task_2"), task("req-9:task_3")
    await repo.record(attempt_values(a, res({"v": "old"}), "completed"))
    a.retry_count = 1
    await repo.record(attempt_values(a, res({"v": "new"}), "completed"))
    await repo.record(attempt_values(b, res(error="no", ok=False), "failed"))  # never completed: not reusable
    await repo.record(attempt_values(c, res({"blob": "x" * (MAX_OUTPUT_BYTES + 1)}), "completed"))  # too big to keep
    got = await repo.latest_completed_outputs("req-9", user_id="u1")
    assert set(got) == {"task_1"} and got["task_1"]["output"] == {"v": "new"} and got["task_1"]["attempt"] == 1
    assert await repo.latest_completed_outputs("req-9", user_id="u2") == {}


@pytest.mark.asyncio
async def test_two_stages_with_the_same_step_id_are_kept_apart(session_factory):
    repo = TaskAttemptRepository(session_factory)
    await repo.record(attempt_values(task("req-5:task_1"), res({"stage": "one"}), "completed"))
    await repo.record(attempt_values(task("req-5:s2:task_1"), res({"stage": "two"}), "completed"))
    assert (await repo.latest_completed_outputs("req-5", user_id="u1", stage=1))["task_1"]["output"] == {"stage": "one"}
    assert (await repo.latest_completed_outputs("req-5", user_id="u1", stage=2))["task_1"]["output"] == {"stage": "two"}
    assert await repo.latest_completed_outputs("req-5", user_id="u1", stage=3) == {}
