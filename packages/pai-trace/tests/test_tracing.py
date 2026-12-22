"""The tracer, trace store, redaction and the application hooks, used the way another project would use them."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pai_trace import EventKind, Tracer, TraceStore, code_refs, get_tracer, redact, sensitive, set_tracer
from pai_trace.decorators import traced


async def test_spans_are_stored_and_written_as_jsonl(tmp_path: Path) -> None:
    store = TraceStore(persist_dir=str(tmp_path), retention_days=1)
    await store.start()
    set_tracer(Tracer(store=store))
    try:
        async with get_tracer().start_trace("job.run", trace_id="t1", attributes={"job": "nightly"}):
            async with get_tracer().span("job.step", api_key="sk-abcdefghijklmnopqrstuvwxyz") as span:
                span.set_attribute("rows", 3)
    finally:
        await store.stop()

    events = store.get_trace("t1")
    step = [e for e in events if e.name == "job.step" and e.kind == EventKind.SPAN_END]
    assert step and step[0].attributes["rows"] == 3
    assert step[0].attributes["api_key"] == "***"  # secret key names are redacted on the way in

    lines = [json.loads(line) for f in tmp_path.rglob("t1.jsonl") for line in f.read_text().splitlines()]
    assert any(line["name"] == "job.step" for line in lines)
    assert "sk-abcdef" not in json.dumps(lines)


async def test_traced_decorator_records_a_span() -> None:
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store=store))

    @traced("math.add", attrs=lambda a, b: {"a": a}, result=lambda out: {"sum": out})
    async def add(a: int, b: int) -> int:
        return a + b

    async with get_tracer().start_trace("calc", trace_id="t2"):
        assert await add(2, 3) == 5

    ends = [e for e in store.get_trace("t2") if e.name == "math.add" and e.kind == EventKind.SPAN_END]
    assert ends[0].attributes["a"] == 2 and ends[0].attributes["sum"] == 5


def test_no_store_means_no_op() -> None:
    set_tracer(Tracer())
    with get_tracer().span("anything") as span:
        span.set_attribute("k", "v")  # nothing to write, nothing raised


def test_application_redaction_pattern_is_added_once() -> None:
    before = redact.redact_text("token myapp_tok_ABC123 here")
    assert "myapp_tok_ABC123" in before
    redact.add_pattern(r"\bmyapp_tok_[A-Za-z0-9]+", "myapp_tok_***")
    redact.add_pattern(r"\bmyapp_tok_[A-Za-z0-9]+", "myapp_tok_***")
    assert redact.redact_text("token myapp_tok_ABC123 here") == "token myapp_tok_*** here"
    # the key=value rule still runs last
    assert redact.redact_text("password=hunter2") == "password=***"


def test_sensitive_defaults_survive_reset() -> None:
    sensitive.configure_result_capture("declared")
    assert sensitive.mask_parameters("notes.type", {"text": "private"}) == {"text": "private"}
    sensitive.set_defaults({"notes.type": ({"text"}, False), "notes.read": (set(), True)})
    sensitive.reset()
    assert sensitive.mask_parameters("notes.type", {"text": "private"}) == {"text": sensitive.MASK}
    assert sensitive.mask_result("notes.read", "secret body") == sensitive.MASK


def test_full_result_capture_is_refused_in_production() -> None:
    assert sensitive.configure_result_capture("full", environment="production") == "hidden"
    with pytest.raises(ValueError):
        sensitive.configure_result_capture("everything")


def _raise_here() -> None:
    raise RuntimeError("boom")


def test_code_refs_follow_the_configured_roots() -> None:
    try:
        _raise_here()
    except RuntimeError as exc:
        error = exc

    code_refs.configure_code_roots({})
    assert code_refs.code_refs(error) == []  # nothing configured: no refs

    code_refs.configure_code_roots({Path(__file__).parent: "tests"})
    refs = code_refs.code_refs(error)
    assert refs[0]["file"] == f"tests/{Path(__file__).name}" and refs[0]["function"] == "_raise_here"
    assert code_refs.origin_text(refs).endswith("in _raise_here")


async def test_count_traces_ignores_the_page(tmp_path: Path) -> None:
    """ISS-0062: the list's ``total`` is the number of matches, not the length of the page."""
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store=store))
    for i in range(5):
        async with get_tracer().start_trace("job.run", trace_id=f"c{i}"):
            pass
    assert len(store.list_traces(limit=2)) == 2
    assert store.count_traces() == 5
    assert store.count_traces(user_id="nobody") == 0
