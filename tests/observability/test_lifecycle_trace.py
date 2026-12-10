"""Work that outlives a request (a transfer, a watch, a terminal session) is one trace, joined from later calls."""
import pytest

from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture(autouse=True)
def _restore_tracer():
    before = get_tracer()
    yield
    set_tracer(before)

async def test_a_lifecycle_trace_collects_spans_from_separate_calls_and_ends_with_its_status():
    from pai.observability.tracer import lifecycle_trace_id
    store = TraceStore(persist_dir=None)
    t = Tracer(store); set_tracer(t)
    tid = lifecycle_trace_id("transfer", "ab:cd/ef")
    assert tid == "transfer_ab_cd_ef"
    started = t.open_lifecycle(tid, "transfer.run", {"user_id": "u1"})
    async def call(name):                     # a later request, with no trace of its own
        with t.resume(tid):
            async with t.span(name):
                pass
    await call("transfer.begin"); await call("transfer.finish")
    t.close_lifecycle(tid, "transfer.run", status="failed", started_at=started, error="checksum_mismatch")
    names = [(e.kind, e.name) for e in store.get_trace(tid)]
    assert names[0] == ("trace.start", "transfer.run") and names[-1] == ("trace.end", "transfer.run")
    assert ("span.end", "transfer.begin") in names and ("span.end", "transfer.finish") in names
    s = store.get_summary(tid)
    assert s.name == "transfer.run" and s.status == "failed" and s.user_id == "u1"

