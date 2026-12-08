from pai.tasks.serialization import serialize_task, trace_id_of


def test_trace_id_is_the_request_id_part_of_the_idempotency_key():
    assert trace_id_of("req-123:task_1") == "req-123"
    assert trace_id_of("req-123:camera.capture:abcdef0123456789") == "req-123"
    assert trace_id_of("schedule:s1:2026-12-08T00:00:00") is None
    assert trace_id_of(None) is None and trace_id_of("nocolon") is None


def test_serialized_task_carries_trace_id():
    out = serialize_task({"id": "t", "status": "failed", "idempotency_key": "req-9:t1"})
    assert out["trace_id"] == "req-9"
