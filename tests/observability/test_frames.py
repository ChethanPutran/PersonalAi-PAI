from pai.devices.models import DeviceFrame
from pai.observability import frames
from pai.observability.store import TraceStore
import pytest

from pai.observability.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture(autouse=True)
def _restore_tracer():
    before = get_tracer()
    yield
    set_tracer(before)


def _setup():
    store = TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    return store


def _frames(store):
    return [e for e in store.get_trace("tr") if e.kind == "span.end" and e.name.startswith("device.frame.")]


async def test_frames_in_both_directions_are_recorded_under_the_executor_span():
    store = _setup()
    tracer = Tracer(store); set_tracer(tracer)
    with tracer.start_trace("run", trace_id="tr"):
        with tracer.span("executor.device.execute_task") as sp:
            assert frames.bind("req1", device_id="dev", task_id="t1")
            frames.record("out", "dev", {"type": "control", "request_id": "req1", "operation": "pause"})
            frames.record("in", "dev", DeviceFrame(type="stream.frame", request_id="req1", sequence=1, data={"x": 1}))
            frames.record("in", "dev", DeviceFrame(type="result", request_id="req1", success=False, error="boom"))
            frames.record("in", "dev", DeviceFrame(type="result", request_id="other"))     # not traced
            frames.record("in", "dev", {"type": "heartbeat", "request_id": "req1"})        # keep-alive: skipped
            info = frames.unbind("req1")
    evs = _frames(store)
    assert [e.name for e in evs] == ["device.frame.out:control", "device.frame.in:stream.frame", "device.frame.in:result"]
    assert all(e.parent_span_id == sp.span_id for e in evs)
    assert evs[2].error == "boom" and evs[1].attributes["frame"]["data"] == {"x": 1}
    assert evs[1].attributes["seq"] == 2 and info == {"frames": 3, "dropped": 0, "stream_frames_seen": 1}


async def test_conversation_frames_are_capped():
    store = _setup()
    tracer = Tracer(store); set_tracer(tracer)
    with tracer.start_trace("run", trace_id="tr"):
        with tracer.span("s"):
            frames.bind("r")
            for i in range(frames.MAX_FRAMES + 5):
                frames.record("in", None, {"type": "event", "request_id": "r", "n": i})
            info = frames.unbind("r")
    assert len(_frames(store)) == frames.MAX_FRAMES and info["dropped"] == 5


async def test_stream_frames_keep_head_sample_and_tail():
    store = _setup()
    tracer = Tracer(store); set_tracer(tracer)
    with tracer.start_trace("run", trace_id="tr"):
        with tracer.span("s"):
            frames.bind("r")
            frames.record("in", None, {"type": "stream.start", "request_id": "r"})
            for i in range(1, 501):
                frames.record("in", None, {"type": "stream.frame", "request_id": "r", "sequence": i})
            frames.record("in", None, {"type": "stream.end", "request_id": "r"})
            info = frames.unbind("r")
    evs = _frames(store)
    idx = [e.attributes.get("stream_index") for e in evs if e.name.endswith("stream.frame")]
    assert idx[:20] == list(range(1, 21))                          # head
    assert 25 * 10 in idx                                          # sampled middle
    assert set(range(491, 501)) <= set(idx)                        # the last 10 frames are all there
    assert evs[0].name.endswith("stream.start") and any(e.name.endswith("stream.end") for e in evs)
    assert info["stream_frames_seen"] == 500 and info["frames"] + info["dropped"] == 502
    assert len(evs) < 100


def test_bind_without_trace_is_a_noop():
    assert frames.bind("x") is False
    frames.record("in", None, {"type": "result", "request_id": "x"})
