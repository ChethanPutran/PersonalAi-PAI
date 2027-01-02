"""The attempt number on the trace spans is the one of the ``task_attempts`` row (PAI-ORCH-008)."""

from pai.tasks.attempts import attempt_number, attempt_values
from pai.tasks.models import Task, TaskResult, TaskStatus, TaskType
from pai_trace.store import TraceStore
from pai_trace.tracer import Tracer, get_tracer, set_tracer


def test_retries_and_resends_both_count_and_match_the_record():
    task = Task(name="x", type=TaskType.ONE_SHOT, capability="files.read", user_id="u1", idempotency_key="r:task_1")
    assert attempt_number(task) == 0
    task.retry_count, task.recovery_count = 2, 1
    record = attempt_values(task, TaskResult(task_id=task.id, success=True), "completed")
    assert record is not None and record["attempt"] == attempt_number(task) == 3


async def test_the_execute_span_and_the_result_carry_the_attempt(task_manager):
    before = get_tracer()
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    try:
        task = Task(
            name="x",
            type=TaskType.LONG_RUNNING,
            capability="test.sleep",  # no such built-in: fails at once, no backoff
            user_id="u",
            session_id="s",
            device_id="self",
            executor_id="builtin_executor",
            status=TaskStatus.INITIALIZED,
            recovery_count=2,
        )
        await task_manager.store.create(task)
        with get_tracer().start_trace("request", trace_id="tr"):
            result = await task_manager.submit(task.id, wait=True)
    finally:
        set_tracer(before)

    assert result is not None and result.metadata["attempt"] == 2
    execute = [e for e in store.get_trace("tr") if e.kind == "span.end" and e.name == "task.execute"]
    assert [e.attributes["attempt"] for e in execute] == [2]
