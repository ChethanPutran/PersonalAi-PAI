from pai.tasks.serialization import serialize_task, trace_id_of


def test_trace_id_is_the_request_id_part_of_the_idempotency_key():
    assert trace_id_of("req-123:task_1") == "req-123"
    assert trace_id_of("req-123:camera.capture:abcdef0123456789") == "req-123"
    assert trace_id_of("schedule:s1:2026-12-08T00:00:00") is None
    assert trace_id_of(None) is None and trace_id_of("nocolon") is None


def test_serialized_task_carries_trace_id():
    out = serialize_task({"id": "t", "status": "failed", "idempotency_key": "req-9:t1"})
    assert out["trace_id"] == "req-9"


def test_serialized_task_names_its_plan_step_and_stage():
    first = serialize_task({"id": "t", "status": "running", "idempotency_key": "req-9:task_2"})
    assert (first["trace_id"], first["step_id"], first["stage"]) == ("req-9", "task_2", 1)
    later = serialize_task({"id": "t", "status": "running", "idempotency_key": "req-9:s2:task_2"})
    assert (later["step_id"], later["stage"]) == ("task_2", 2)


def test_a_task_no_plan_created_has_no_step():
    for key in (None, "schedule:s1:2026-12-08T00:00:00", "nocolon"):
        out = serialize_task({"id": "t", "status": "queued", "idempotency_key": key})
        assert out["step_id"] is None and out["stage"] == 1
