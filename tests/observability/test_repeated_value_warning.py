"""A large value written again by another span of the same trace is warned about, in the trace (trace 194f5523)."""
import pytest

from pai.observability import tracer as T
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_attribute_once, set_tracer

DEVICES = [{"id": f"d{i}", "name": f"device {i}", "status": "online", "capabilities": []} for i in range(40)]
BIG = [{"id": f"task_{i}", "capability": "files.grep", "parameters": {"pattern": "error"}} for i in range(40)]


@pytest.fixture(autouse=True)
def _on():
    before = get_tracer()
    T.configure_repeat_warning(1500)
    T._content_seen.clear(); T._waste.clear(); T._logged_repeats.clear()
    yield
    T.configure_repeat_warning(1500)
    set_tracer(before)


def run(fn, trace_id="t"):
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    tracer = get_tracer()
    with tracer.start_trace("run", trace_id=trace_id):
        fn(tracer)
    return store


def ends(store, name, trace_id="t"):
    return [e for e in store.get_trace(trace_id) if e.name == name and e.kind == "span.end"]


def test_a_second_span_with_the_same_large_value_is_warned_and_the_first_is_not():
    def go(tr):
        with tr.span("orchestrator.execute_plan") as a:
            a.set_attribute("tasks", BIG)
        with tr.span("orchestrator.execute_tools") as b:
            b.set_attribute("tasks", BIG)
    store = run(go)
    first, = ends(store, "orchestrator.execute_plan")
    second, = ends(store, "orchestrator.execute_tools")
    assert "trace_warnings" not in first.attributes
    w, = second.attributes["trace_warnings"]
    assert w["code"] == "repeated_value" and w["key"] == "tasks" and w["bytes"] > 1500
    assert w["first_seen_in"]["span"] == "orchestrator.execute_plan" and w["first_seen_in"]["span_id"] == first.span_id
    assert "set_attribute_once" in w["hint"]
    end = next(e for e in store.get_trace("t") if e.kind == "trace.end")
    assert end.attributes["repeated_value_count"] == 1 and end.attributes["repeated_bytes"] == w["bytes"]


def test_no_warning_for_one_span_small_values_allowed_pairs_or_once_only_writes():
    def go(tr):
        with tr.span("a", ) as a:                         # its own start and end events carry the same value
            a.set_attribute("tasks", BIG)
        with tr.span("b") as b:
            b.set_attribute("note", "x" * 200)            # small
        with tr.span("c") as c:
            c.set_attribute("note", "x" * 200)
        with tr.span("dag.execute") as d:                  # a repeat a reader needs
            d.set_attribute("tasks", BIG)
        with tr.span("e") as e:
            set_attribute_once(e, "devices", DEVICES)
        with tr.span("f") as f:
            set_attribute_once(f, "devices", DEVICES)     # written as a pointer: nothing repeated
    store = run(go)
    assert not [e for e in store.get_trace("t") if "trace_warnings" in e.attributes]
    assert "repeated_value_count" not in next(e for e in store.get_trace("t") if e.kind == "trace.end").attributes


def test_llm_and_tool_events_are_checked_and_each_trace_is_separate():
    from pai.observability import sensitive
    sensitive.configure_result_capture("full")          # the default hides tool output, which would leave nothing to compare
    def go(tr):
        with tr.span("x"):
            tr.log_tool_call(capability="web.search", plugin="p", device_id="d", result={"text": "r" * 3000})
        with tr.span("y"):
            tr.log_tool_call(capability="web.search", plugin="p", device_id="d", result={"text": "r" * 3000})
    store = run(go, "t1")
    assert len([e for e in store.get_trace("t1") if "trace_warnings" in e.attributes]) == 1
    sensitive.reset()
    store2 = run(lambda tr: [tr.span("x").__enter__().set_attribute("tasks", BIG)], "t2")     # a new trace starts clean
    assert not [e for e in store2.get_trace("t2") if "trace_warnings" in e.attributes]


def test_the_warning_can_be_turned_off_and_sets_the_threshold():
    def go(tr):
        for n in ("a", "b"):
            with tr.span(n) as s:
                s.set_attribute("tasks", BIG)
    T.configure_repeat_warning(0)
    assert not [e for e in run(go, "off").get_trace("off") if "trace_warnings" in e.attributes]
    T.configure_repeat_warning(10 ** 7)
    assert not [e for e in run(go, "high").get_trace("high") if "trace_warnings" in e.attributes]


def test_the_log_says_so_once_per_span_and_key(capsys):
    from loguru import logger
    seen = []
    sink = logger.add(lambda m: seen.append(m), level="WARNING")
    try:
        def go(tr):
            for n in ("a", "b", "b", "b"):
                with tr.span(n) as s:
                    s.set_attribute("tasks", BIG)
        run(go)
    finally:
        logger.remove(sink)
    assert len([m for m in seen if "trace waste" in str(m)]) == 1


def test_the_config_default_and_the_reload_group():
    from pai.config.app import Config
    from pai.config.reload import LIVE_GROUPS
    assert Config().tracing.warn_repeated_min_bytes == 1500
    assert "tracing.warn_repeated_min_bytes" in LIVE_GROUPS["tracing"]
