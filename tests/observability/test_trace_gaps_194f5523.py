"""Trace gaps found in trace 194f5523: skipped tasks without a reason, a failed root without a cause, an untimed query."""

import asyncio
import uuid

from pai.config.models.memory import LongTermMemoryConfig
from pai.memory.long_term import LongTermMemory
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer
from pai.orchestration.execution_context import ExecutionContext
from pai.orchestration.orchestrator import TaskOrchestrator
from pai.planning.dag_scheduler import DAGScheduler
from pai.planning.models import TaskSpec
from pai.tasks.models import TaskResult


def _tracer():
    before = get_tracer()
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    return store, before


def test_dag_execute_says_why_a_task_failed_and_why_others_were_skipped():
    class Bus:
        async def publish(self, *a, **k):
            pass

    class TM:
        def is_initialized(self):
            return True

        async def run(self, spec, context, wait=True):
            return TaskResult(task_id=str(uuid.uuid4()), success=False, error="file_not_found: /x", device_id="d")

    store, before = _tracer()
    try:
        tracer = get_tracer()
        specs = [
            TaskSpec(id="a", capability="files.read", parameters={"path": "/x"}),
            TaskSpec(id="b", capability="text.summarize", parameters={"text": "t"}, depends_on=["a"]),
        ]
        with tracer.start_trace("run", trace_id="tr"):
            out = asyncio.run(
                DAGScheduler(event_bus=Bus(), task_manager=TM()).execute(
                    specs, ExecutionContext(user_id="u", session_id="s")
                )
            )
        end = next(e for e in store.get_trace("tr") if e.name == "dag.execute" and e.kind == "span.end")
    finally:
        set_tracer(before)
    assert out.status.value == "failed"
    assert end.attributes["failed_errors"] == {"a": "file_not_found: /x"}
    assert end.attributes["skipped_reasons"] == {"b": "dependency failed: ['a']"}


def test_a_failed_root_trace_names_the_failing_step():
    store, before = _tracer()
    try:
        tracer = get_tracer()
        result = {
            "status": "failed",
            "results": [
                {
                    "task_id": "task_2",
                    "capability": "files.grep",
                    "status": "failed",
                    "error": "RefError: reference_not_allowed: 'path' names a file",
                },
                {"task_id": "task_5", "capability": "text.summarize", "status": "skipped"},
                {"task_id": "task_1", "capability": "files.list", "status": "completed"},
            ],
        }
        with tracer.start_trace("orchestrator.run", trace_id="tr") as session:
            session.set_status("failed", **TaskOrchestrator._outcome_for_trace(result))
        end = next(e for e in store.get_trace("tr") if e.kind == "trace.end")
    finally:
        set_tracer(before)
    assert end.error.startswith("files.grep: RefError: reference_not_allowed")
    assert end.attributes["status"] == "failed" and end.attributes["skipped_count"] == 1
    assert end.attributes["failed_steps"][0]["task_id"] == "task_2"
    assert TaskOrchestrator._outcome_for_trace({"status": "completed", "results": []}) == {}


def test_long_term_recall_reports_where_the_time_went(tmp_path):
    async def go():
        store, before = _tracer()
        ltm = LongTermMemory(LongTermMemoryConfig(db_url=f"sqlite+aiosqlite:///{tmp_path / 'long.db'}"))
        await ltm.initialize()
        try:
            with get_tracer().start_trace("run", trace_id="tr"):
                await ltm.get_relevant("find the largest logs", user_id="u1")
            return next(e for e in store.get_trace("tr") if e.name == "long_term.get_relevant" and e.kind == "span.end")
        finally:
            await ltm.shutdown()
            set_tracer(before)

    end = asyncio.run(go())
    for key in ("connect_ms", "execute_ms", "fetch_ms", "row_count", "keyword_count", "query_ms"):
        assert key in end.attributes, key
