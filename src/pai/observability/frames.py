"""Trace the frames exchanged with a device for one invocation, in both directions.

A device answers on its own WebSocket task, which belongs to no request, so the reply cannot find the trace through
the context variable. The device executor therefore `bind`s the invoke's `request_id` to its trace and span; the
device manager (outbound) and the WS route (inbound) then call `record` for every frame carrying that id, and each
becomes a `device.frame.in|out:<type>` span under the executor's span: result, control/ack, stream frames, progress
events, errors. A long-running task shows the whole conversation, in order, with the time since the invoke.

Bounded: at most `MAX_FRAMES` per invocation are written in full (a stream can be thousands of frames); the rest are
counted and the count is reported by `unbind`.
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional

from pai.observability.tracer import current_span_id, current_trace_id, get_tracer

MAX_FRAMES = 100
# Frame types that are not part of a task's conversation (keep-alives, high-rate side channels).
_SKIP = frozenset({"ping", "pong", "heartbeat", "heartbeat_ack", "channel.data", "channel.event",
                  "terminal.output", "terminal.ready", "terminal.exit", "terminal.input"})


class _Bound:
    __slots__ = ("trace_id", "span_id", "device_id", "task_id", "t0", "count", "dropped")

    def __init__(self, trace_id: str, span_id: str, device_id: Optional[str], task_id: Optional[str]):
        self.trace_id, self.span_id, self.device_id, self.task_id = trace_id, span_id, device_id, task_id
        self.t0 = time.time()
        self.count = 0
        self.dropped = 0


_bound: Dict[str, _Bound] = {}


def bind(request_id: str, *, device_id: Optional[str] = None, task_id: Optional[str] = None) -> bool:
    """Start tracing frames for `request_id` under the span running now. False when there is no active trace."""
    trace_id, span_id = current_trace_id(), current_span_id()
    if not request_id or trace_id is None or span_id is None:
        return False
    _bound[request_id] = _Bound(trace_id, span_id, device_id, task_id)
    return True


def unbind(request_id: str) -> Dict[str, Any]:
    """Stop tracing `request_id`; returns {frames, dropped} for the caller's span."""
    b = _bound.pop(request_id, None)
    return {"frames": b.count, "dropped": b.dropped} if b else {}


def record(direction: str, device_id: Optional[str], frame: Any) -> None:
    """Record one frame ("in" = device -> backend, "out" = backend -> device) if its request is being traced."""
    try:
        data = frame if isinstance(frame, dict) else frame.model_dump(mode="json", exclude_none=True)
        rid = data.get("request_id")
        b = _bound.get(rid) if rid else None
        ftype = str(data.get("type") or "unknown")
        if b is None or ftype in _SKIP:
            return
        if b.count >= MAX_FRAMES:
            b.dropped += 1
            return
        b.count += 1
        now = time.time()
        attrs = {"direction": "device → backend" if direction == "in" else "backend → device",
                 "seq": b.count, "since_invoke_ms": round((now - b.t0) * 1000, 1),
                 "device_id": device_id or b.device_id, "task_id": b.task_id, "frame": data}
        err = data.get("error") if direction == "in" else None
        get_tracer().record_span(b.trace_id, f"device.frame.{direction}:{ftype}", start=now, end=now,
                                 attributes=attrs, error=str(err) if err else None, parent_span_id=b.span_id)
    except Exception:       # tracing must never break message handling
        return
