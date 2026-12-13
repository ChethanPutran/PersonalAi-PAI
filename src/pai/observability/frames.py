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
from collections import deque
from typing import Any

from pai.observability.sensitive import mask_parameters, mask_result
from pai.observability.tracer import current_span_id, current_trace_id, get_tracer

MAX_FRAMES = 200  # hard cap of recorded frames per invocation (tracing.max_frames_per_request)
STREAM_SAMPLE_EVERY = 25  # after the first STREAM_HEAD stream frames, record every Nth (tracing.stream_sample_every)
STREAM_HEAD = 20
STREAM_TAIL = 10  # the last frames of a stream are kept too: written when the invocation ends
_STREAM = "stream.frame"
# Frame types that are not part of a task's conversation (keep-alives, high-rate side channels).
_SKIP = frozenset(
    {
        "ping",
        "pong",
        "heartbeat",
        "heartbeat_ack",
        "channel.data",
        "channel.event",
        "terminal.output",
        "terminal.ready",
        "terminal.exit",
        "terminal.input",
    }
)


def configure(*, max_frames: int | None = None, stream_sample_every: int | None = None) -> None:
    global MAX_FRAMES, STREAM_SAMPLE_EVERY
    if max_frames is not None:
        MAX_FRAMES = max(1, int(max_frames))
    if stream_sample_every is not None:
        STREAM_SAMPLE_EVERY = max(1, int(stream_sample_every))


class _Bound:
    __slots__ = (
        "capability",
        "count",
        "device_id",
        "dropped",
        "span_id",
        "streams",
        "t0",
        "tail",
        "task_id",
        "trace_id",
    )

    def __init__(self, trace_id: str, span_id: str, device_id: str | None, task_id: str | None) -> None:
        self.trace_id, self.span_id, self.device_id, self.task_id = trace_id, span_id, device_id, task_id
        self.capability: str | None = None
        self.t0 = time.time()
        self.count = 0  # frames written
        self.dropped = 0  # frames seen but not written (sampled out or over the cap)
        self.streams = 0  # stream frames seen
        self.tail: deque[tuple[float, str, str | None, dict[str, Any], int]] = deque(maxlen=STREAM_TAIL)


_bound: dict[str, _Bound] = {}


def bind(
    request_id: str, *, device_id: str | None = None, task_id: str | None = None, capability: str | None = None
) -> bool:
    """Start tracing frames for `request_id` under the span running now. False when there is no active trace."""
    trace_id, span_id = current_trace_id(), current_span_id()
    if not request_id or trace_id is None or span_id is None:
        return False
    _bound[request_id] = _Bound(trace_id, span_id, device_id, task_id)
    _bound[request_id].capability = capability
    return True


def unbind(request_id: str) -> dict[str, Any]:
    """Stop tracing `request_id` (writing the unwritten tail of a stream); returns {frames, dropped, ...}."""
    b = _bound.pop(request_id, None)
    if b is None:
        return {}
    for now, direction, device_id, data, index in b.tail:
        _write(b, now, direction, device_id, data, stream_index=index)
    info: dict[str, Any] = {"frames": b.count, "dropped": b.dropped}
    if b.streams:
        info["stream_frames_seen"] = b.streams
    return info


def _write(b: _Bound, now: float, direction: str, device_id: str | None, data: dict[str, Any], **extra: Any) -> None:
    if b.count >= MAX_FRAMES:
        b.dropped += 1
        return
    b.count += 1
    ftype = str(data.get("type") or "unknown")
    attrs = {
        "direction": "device → backend" if direction == "in" else "backend → device",
        "seq": b.count,
        "since_invoke_ms": round((now - b.t0) * 1000, 1),
        "device_id": device_id or b.device_id,
        "task_id": b.task_id,
        "frame": mask_frame(b.capability, data),
        **extra,
    }
    err = data.get("error") if direction == "in" else None
    get_tracer().record_span(
        b.trace_id,
        f"device.frame.{direction}:{ftype}",
        start=now,
        end=now,
        attributes=attrs,
        error=str(err) if err else None,
        parent_span_id=b.span_id,
    )


def mask_frame(capability: str | None, data: dict[str, Any]) -> dict[str, Any]:
    """A frame as it may appear in a trace: the capability's sensitive output / parameters hidden."""
    if not capability or not isinstance(data, dict):
        return data
    out = dict(data)
    for key in ("result", "data"):
        if key in out:
            out[key] = mask_result(capability, out[key])
    if "parameters" in out:
        out["parameters"] = mask_parameters(capability, out["parameters"])
    return out


def record(direction: str, device_id: str | None, frame: Any) -> None:
    """Record one frame ("in" = device -> backend, "out" = backend -> device) if its request is being traced.

    Conversation frames (result, control, ack, events, stream start/end) are always written; a stream's data frames
    are sampled: the first STREAM_HEAD, then every STREAM_SAMPLE_EVERY-th, and the last STREAM_TAIL on unbind.
    """
    try:
        data = frame if isinstance(frame, dict) else frame.model_dump(mode="json", exclude_none=True)
        rid = data.get("request_id")
        b = _bound.get(rid) if rid else None
        ftype = str(data.get("type") or "unknown")
        if b is None or ftype in _SKIP:
            return
        now = time.time()
        if ftype == _STREAM:
            b.streams += 1
            if b.streams <= STREAM_HEAD or b.streams % STREAM_SAMPLE_EVERY == 0:
                _write(b, now, direction, device_id, data, stream_index=b.streams)
            else:
                if len(b.tail) == b.tail.maxlen:
                    b.dropped += 1  # pushed out of the tail: never written
                b.tail.append((now, direction, device_id, data, b.streams))
            return
        _write(b, now, direction, device_id, data)
    except Exception:  # noqa: BLE001 - tracing must never break message handling
        return
