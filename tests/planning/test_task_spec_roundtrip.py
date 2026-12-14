"""TaskSpec survives to_dict / from_dict (ISS-0007)."""

from __future__ import annotations

from pai.planning.models import TaskSpec
from pai.tasks.models import TaskType


def test_confirmation_and_retry_fields_round_trip() -> None:
    spec = TaskSpec(
        id="t1",
        capability="files.write",
        requires_confirmation=True,
        confirmation_reason="writes a file",
        retryable=False,
        retry_count=0,
    )
    back = TaskSpec.from_dict(spec.to_dict())
    assert back.requires_confirmation is True
    assert back.confirmation_reason == "writes a file"
    assert back.retryable is False
    assert back.retry_count == 0


def test_a_missing_type_defaults_to_one_shot() -> None:
    assert TaskSpec.from_dict({"id": "t1", "capability": "x.y"}).type is TaskType.ONE_SHOT
