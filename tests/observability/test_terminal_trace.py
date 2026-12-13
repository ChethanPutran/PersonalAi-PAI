"""A terminal session is one trace of sizes and counts. What is typed and printed is never in it."""

import pytest

from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer
from pai.terminal.service import TerminalError, TerminalService


@pytest.fixture
def store():
    before, s = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(s))
    yield s
    set_tracer(before)


def _service(fail_send=False):
    sent = []

    async def send(device_id, frame):
        if fail_send:
            raise RuntimeError("offline")
        sent.append((device_id, frame))

    return TerminalService(send_to_device=send, audit=lambda *a, **k: None), sent


async def test_a_session_trace_has_counts_and_no_content(store):
    svc, _ = _service()
    sid = svc.create("u1", "dev1")["session_id"]
    await svc.attach("u1", sid, 80, 24)
    await svc.on_device_frame("dev1", {"type": "terminal.ready", "session_id": sid})
    await svc.viewer_frame(sid, {"type": "input", "data": "echo SECRET-PASSWORD\n"})
    await svc.on_device_frame("dev1", {"type": "terminal.output", "session_id": sid, "data": "SECRET-PASSWORD\r\n"})
    await svc.on_device_frame(
        "dev1", {"type": "terminal.exit", "session_id": sid, "code": 0, "reason": "the shell ended"}
    )
    tid = f"terminal_{sid}"
    ev = store.get_trace(tid)
    assert "SECRET-PASSWORD" not in repr([(e.name, e.attributes) for e in ev])
    assert (ev[0].kind, ev[0].name) == ("trace.start", "terminal.run") and ev[0].attributes["device_id"] == "dev1"
    assert [e.name for e in ev if e.kind == "span.end"].count("terminal.attach") == 1
    assert any(e.name == "terminal.ready" for e in ev)
    end = ev[-1]
    assert end.kind == "trace.end" and end.attributes["status"] == "completed" and end.attributes["exit_code"] == 0
    assert end.attributes["input_bytes"] == len("echo SECRET-PASSWORD\n") and end.attributes["output_frames"] == 1


async def test_an_unreachable_device_fails_the_attach_and_the_trace(store):
    svc, _ = _service(fail_send=True)
    sid = svc.create("u1", "dev1")["session_id"]
    with pytest.raises(TerminalError):
        await svc.attach("u1", sid, 80, 24)
    ev = store.get_trace(f"terminal_{sid}")
    assert any(e.kind == "span.end" and e.name == "terminal.attach" and e.error for e in ev)
    assert store.get_summary(f"terminal_{sid}").status == "failed"


async def test_turning_the_switch_off_ends_the_trace_cancelled(store):
    svc, _ = _service()
    sid = svc.create("u1", "dev1")["session_id"]
    await svc.switch_disabled("dev1")
    assert store.get_summary(f"terminal_{sid}").status == "cancelled"
