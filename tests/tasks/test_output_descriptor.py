import hashlib
import json

import pytest

from pai.observability import sensitive
from pai.observability.views import result_entries_view, task_result_view
from pai.tasks.models import TaskResult
from pai.tasks.values import HASH_LIMIT_BYTES, ValueKind, describe_output


def test_text_reports_utf8_size_and_hash_not_the_value():
    d = describe_output("héllo secret-token-123")
    assert d.kind is ValueKind.TEXT and d.size_bytes == len("héllo secret-token-123".encode())
    assert d.sha256 == hashlib.sha256("héllo secret-token-123".encode()).hexdigest()
    assert "secret-token-123" not in json.dumps(d.to_dict())


@pytest.mark.parametrize(
    "value, kind",
    [
        (None, ValueKind.NONE),
        (True, ValueKind.BOOLEAN),
        (0, ValueKind.NUMBER),
        (3.5, ValueKind.NUMBER),
        ("x", ValueKind.TEXT),
        (b"\x00\x01", ValueKind.BINARY),
        ([1, 2, 3], ValueKind.LIST),
        ({"a": 1}, ValueKind.JSON),
    ],
)
def test_kinds(value, kind):
    assert describe_output(value).kind is kind


def test_bool_is_not_a_number_and_empty_is_none_kind_without_hash():
    assert describe_output(False).kind is ValueKind.BOOLEAN
    n = describe_output(None)
    assert n.kind is ValueKind.NONE and n.sha256 is None and n.size_bytes == 0


def test_json_reports_key_names_only_and_is_hash_stable_across_key_order():
    a = describe_output({"user": "alice", "password": "pw", "n": 1})
    b = describe_output({"n": 1, "password": "pw", "user": "alice"})
    assert a.keys == ["n", "password", "user"] and a.sha256 == b.sha256
    assert "alice" not in json.dumps(a.to_dict())


def test_list_counts_items():
    d = describe_output(["a", "b"])
    assert d.kind is ValueKind.LIST and d.item_count == 2 and d.sha256


def test_file_shape_gives_name_size_hash_never_the_path():
    d = describe_output(
        {
            "_pai_file": {
                "path": "/home/me/.hidden/report.pdf",
                "media_type": "application/pdf",
                "size_bytes": 1234,
                "sha256": "a" * 64,
            }
        }
    )
    assert d.kind is ValueKind.FILE and d.name == "report.pdf" and d.size_bytes == 1234
    assert d.media_type == "application/pdf" and d.sha256 == "a" * 64
    assert "/home/me" not in json.dumps(d.to_dict())


def test_huge_output_is_sized_but_not_hashed():
    d = describe_output("x" * (HASH_LIMIT_BYTES + 1))
    assert d.size_bytes == HASH_LIMIT_BYTES + 1 and d.sha256 is None


def test_sensitive_output_reports_only_the_kind():
    d = describe_output("my clipboard password", sensitive=True)
    assert d.to_dict() == {"kind": "text", "sensitive": True}


def test_pydantic_model_is_json_and_odd_objects_never_raise():
    assert describe_output(TaskResult(task_id="t", success=True)).kind is ValueKind.JSON

    class Bad:
        def __repr__(self):
            raise RuntimeError("boom")

    assert describe_output(Bad()).kind is ValueKind.JSON


def test_task_result_view_carries_the_descriptor_and_hides_sensitive_content():
    r = TaskResult(task_id="t", success=True, output="file contents with a secret")
    plain = task_result_view(r, "web.search")
    assert plain["output_descriptor"]["kind"] == "text" and plain["output_descriptor"]["sha256"]
    private = task_result_view(r, "files.read")  # files.read output is declared sensitive
    assert private["output_descriptor"] == {"kind": "text", "sensitive": True}
    assert "secret" not in json.dumps(private)


def test_result_entries_view_adds_descriptors_per_entry():
    sensitive.reset()
    out = result_entries_view(
        [
            {"task_id": "t1", "capability": "web.search", "output": {"a": 1}},
            {"task_id": "t2", "capability": "clipboard.read", "output": "pw"},
            {"task_id": "t3", "status": "failed", "error": "x"},
        ]
    )
    assert out[0]["output_descriptor"]["kind"] == "json"
    assert out[1]["output_descriptor"] == {"kind": "text", "sensitive": True}
    assert "output_descriptor" not in out[2]
