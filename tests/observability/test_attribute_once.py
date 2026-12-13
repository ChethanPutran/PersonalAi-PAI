"""`set_attribute_once`: a big list repeated by many spans of one trace is written in full once (trace 194f5523)."""

from pai.observability.store import TraceStore
from pai.observability.tracer import NoOpSpan, Tracer, get_tracer, set_attribute_once, set_tracer

DEVICES = [{"id": f"d{i}", "name": f"device {i}", "status": "online", "capabilities": []} for i in range(6)]


def _run(fn):
    before = get_tracer()
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    try:
        fn(get_tracer())
    finally:
        set_tracer(before)
    return store


def ends(store, trace_id, name):
    return [e for e in store.get_trace(trace_id) if e.name == name and e.kind == "span.end"]


def test_an_identical_value_is_written_once_per_trace_and_later_spans_point_to_it():
    def go(tracer):
        with tracer.start_trace("run", trace_id="t1"):
            for _ in range(3):
                with tracer.span("device_manager.list_devices") as span:
                    set_attribute_once(span, "devices", DEVICES)
                    span.set_attribute("count", len(DEVICES))

    store = _run(go)
    first, second, third = ends(store, "t1", "device_manager.list_devices")
    assert first.attributes["devices"] == DEVICES and "devices_same_as_span" not in first.attributes
    for later in (second, third):
        assert "devices" not in later.attributes and later.attributes["devices_same_as_span"] == first.span_id
        assert later.attributes["count"] == 6  # the small facts stay on every span


def test_a_changed_value_is_written_in_full_and_becomes_the_new_reference():
    changed = [dict(d) for d in DEVICES]
    changed[0]["status"] = "offline"

    def go(tracer):
        with tracer.start_trace("run", trace_id="t2"):
            for value in (DEVICES, changed, changed):
                with tracer.span("s") as span:
                    set_attribute_once(span, "devices", value)

    a, b, c = ends(_run(go), "t2", "s")
    assert a.attributes["devices"] == DEVICES and b.attributes["devices"] == changed
    assert "devices" not in c.attributes and c.attributes["devices_same_as_span"] == b.span_id


def test_traces_are_independent_and_outside_a_trace_the_value_is_always_written():
    def go(tracer):
        for tid in ("t3", "t4"):
            with tracer.start_trace("run", trace_id=tid):
                with tracer.span("s") as span:
                    set_attribute_once(span, "devices", DEVICES)

    store = _run(go)
    assert ends(store, "t3", "s")[0].attributes["devices"] == DEVICES
    assert ends(store, "t4", "s")[0].attributes["devices"] == DEVICES

    class Plain:
        def __init__(self):
            self.attributes = {}

        def set_attribute(self, k, v):
            self.attributes[k] = v

    plain = Plain()
    assert set_attribute_once(plain, "devices", DEVICES) and plain.attributes["devices"] == DEVICES
    assert set_attribute_once(NoOpSpan(), "devices", DEVICES) is True


def test_a_span_that_keeps_the_models_answer_points_to_the_llm_event_instead_of_copying_it():
    answer = '[{"id": "task_1", "capability": "files.grep"}]' * 40

    def go(tracer):
        with tracer.start_trace("run", trace_id="t5"):
            with tracer.span("decomposer.decompose") as span:
                with tracer.span("router.generate_request"):
                    tracer.log_llm_call(provider="local", model="m", prompt="p", response=answer, route="planner")
                set_attribute_once(span, "response", answer)

    store = _run(go)
    event = next(e for e in store.get_trace("t5") if e.kind == "llm.response")
    span = ends(store, "t5", "decomposer.decompose")[0]
    assert event.attributes["response"] == answer
    assert "response" not in span.attributes and span.attributes["response_same_as_span"] == event.span_id
