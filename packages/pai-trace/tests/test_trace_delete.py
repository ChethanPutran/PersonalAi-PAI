"""Traces can be found by an attribute and deleted for good: memory, files, full values, late events."""

from __future__ import annotations

from pathlib import Path

from pai_trace import Tracer, TraceStore


async def test_a_deleted_trace_leaves_nothing_and_does_not_come_back(tmp_path: Path) -> None:
    store = TraceStore(persist_dir=str(tmp_path), retention_days=1)
    await store.start()
    tracer = Tracer(store=store)
    async with tracer.start_trace("request", trace_id="gone", attributes={"session_id": "s1"}):
        async with tracer.span("step", text="marker-gone"):
            pass
        store.put_blob("gone", "marker-gone " * 500)
    async with tracer.start_trace("request", trace_id="gone-child-1", attributes={"text": "marker-gone"}):
        pass
    async with tracer.start_trace("request", trace_id="kept", attributes={"session_id": "s2"}):
        pass
    await store.stop()

    again = TraceStore(persist_dir=str(tmp_path), retention_days=1)
    await again.start()
    tracer = Tracer(store=again)
    assert again.find(session_id="s1") == ["gone"]
    assert await again.delete(["gone", "../kept"], prefixes=["gone-child-"]) >= 2
    async with tracer.start_trace("request", trace_id="gone", attributes={"text": "marker-gone"}):  # a late writer
        pass
    await again.stop()

    assert again.get_trace("gone") == [] and again.get_trace("gone-child-1") == []
    assert again.get_trace("kept")
    left = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert left and not [p for p in left if b"marker-gone" in p.read_bytes()]
