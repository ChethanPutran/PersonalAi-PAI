"""A step the user declined or stopped is explained by "why did this fail?" (ISS-0457): the real confirmation gate and
the real ``TaskManager.cancel`` write the trace, and the analyzer reads it."""

import asyncio

import anyio
import pytest

from pai.causal import build_graph, diagnose, schema
from pai.orchestration.execution_context import ExecutionContext
from pai.planning.models import TaskSpec
from pai.tasks import models
from pai_trace.store import TraceStore
from pai_trace.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture
def traces():
    before, store = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    yield store
    set_tracer(before)


async def _stop_while_asked(kit, reason):
    """Run a step that asks first, the way the scheduler traces it, and cancel it while it waits."""
    spec = TaskSpec(
        id="task_1", name="photo", capability="act.low", parameters={}, preferred_device=kit.device, retry_count=0
    )
    ctx = ExecutionContext(user_id=kit.user, session_id="s1", metadata={"allowed_devices": [kit.device]})
    planned = [{"id": "task_1", "capability": "act.low", "depends_on": []}]
    tracer = get_tracer()
    with tracer.start_trace("chat", trace_id="tr"):
        async with tracer.span("dag.execute", tasks=planned):
            async with tracer.span("dag.task:act.low", task_id="task_1", capability="act.low") as span:
                job = asyncio.create_task(kit.tm.run(spec, ctx, wait=True))
                task = None
                while task is None or task.confirmation is None:
                    await asyncio.sleep(0.02)
                    task = await kit.tm.find_by_idempotency_key(
                        f"{ctx.request_id}:{spec.id}", user_id=kit.user, session_id="s1"
                    )
                await kit.tm.cancel(task.id, reason=reason)
                result = await job
                span.set_attribute("result", {"success": result.success, "error": result.error})


async def test_a_declined_approval_is_the_reason(kit, traces):
    await _stop_while_asked(kit, models.CONFIRMATION_DENIED)
    d = diagnose(build_graph(traces.get_trace("tr")))
    assert d.root_cause.code == "approval_declined" and d.confidence == "high" and not d.unknown
    assert any(models.CONFIRMATION_DENIED in e for e in d.evidence)


async def test_a_step_cancelled_while_it_waits_says_it_was_waiting_for_approval(kit, traces):
    await _stop_while_asked(kit, None)
    d = diagnose(build_graph(traces.get_trace("tr")))
    assert d.root_cause.code == "stopped_at_approval"
    assert any("Cancelled by user" in e for e in d.evidence)


async def test_a_request_whose_connection_closed_is_not_an_unknown_failure(traces):
    """Stop in the chat closes the connection; the web framework then cancels the request through a cancel scope."""
    tracer = get_tracer()

    async def request() -> None:
        planned = [{"id": "task_1", "capability": "gmail.search_threads", "depends_on": []}]
        with tracer.start_trace("chat", trace_id="tr"):
            async with tracer.span("dag.execute", tasks=planned):
                async with tracer.span(
                    "dag.task:gmail.search_threads", task_id="task_1", capability="gmail.search_threads"
                ):
                    await anyio.sleep(30)

    async with anyio.create_task_group() as group:
        group.start_soon(request)
        await anyio.sleep(0.05)
        group.cancel_scope.cancel()

    d = diagnose(build_graph(traces.get_trace("tr")))
    assert d.root_cause.code == "request_ended" and d.confidence == "high" and not d.unknown
    assert not any("cancel scope" in e for e in d.evidence)  # said in words, not as a framework message


def test_the_analysis_uses_the_same_words_as_the_runtime():
    assert schema.TASK_CANCELLED == models.TASK_CANCELLED
    assert schema.CONFIRMATION_DENIED == models.CONFIRMATION_DENIED
