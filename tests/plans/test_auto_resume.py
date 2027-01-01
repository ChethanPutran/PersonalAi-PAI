"""Which interrupted plans may be resumed automatically (pai.plans.auto_resume, PAI-ORCH-025 5.3)."""

from datetime import UTC, datetime, timedelta

import pytest

from pai.plans.auto_resume import ineligible_reason

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def row(**over):
    base = {
        "status": "interrupted",
        "user_id": "u",
        "kind": "initial",
        "created_at": NOW - timedelta(minutes=5),
        "extra": {"origin": "user_direct"},
        "tasks": [{"id": "a", "capability": "files.read"}, {"id": "b", "capability": "files.write"}],
    }
    base.update(over)
    return base


def why(r, completed=(), irreversible=()):
    return ineligible_reason(r, now=NOW, max_age_minutes=30, completed=completed, irreversible=irreversible)


def test_a_recent_user_plan_without_irreversible_steps_is_eligible():
    assert why(row()) is None


@pytest.mark.parametrize(
    "over,reason",
    [
        ({"status": "completed"}, "not_interrupted"),
        ({"user_id": None}, "no_owner"),
        ({"tasks": []}, "no_steps"),
        ({"extra": {}}, "origin_not_resumable"),  # recorded before origins existed
        ({"extra": {"origin": "voice"}}, "origin_not_resumable"),
        ({"extra": {"origin": "agent_autonomous"}}, "origin_not_resumable"),
        ({"extra": {"origin": "scheduled"}}, "origin_not_resumable"),
        ({"kind": "resume"}, "already_resumed_once"),  # a resume that was interrupted again
        ({"extra": {"origin": "user_direct", "auto_resume": True}}, "already_resumed_once"),
        ({"created_at": NOW - timedelta(minutes=31)}, "too_old"),
        ({"created_at": None}, "too_old"),
    ],
)
def test_ineligible_reasons(over, reason):
    assert why(row(**over)) == reason


def test_an_irreversible_step_that_has_not_completed_keeps_the_plan_manual():
    assert why(row(), irreversible={"files.write"}) == "irreversible_step_left"


@pytest.mark.parametrize("capability", ["files.delete", "notifications.send", "shell.exec", "somebody.elses"])
def test_a_step_that_must_not_happen_twice_keeps_the_plan_manual_without_any_declaration(capability: str) -> None:
    """No plugin declares `sideEffects`, so the table in code has to know it (ISS-0520)."""
    tasks = [{"id": "a", "capability": "files.read"}, {"id": "b", "capability": capability}]
    assert why(row(tasks=tasks)) == "irreversible_step_left"
    assert why(row(tasks=tasks), completed={"b"}) is None


def test_an_irreversible_step_that_already_completed_does_not_block():
    assert why(row(), completed={"b"}, irreversible={"files.write"}) is None


def test_a_naive_timestamp_from_sqlite_is_read_as_utc():
    assert why(row(created_at=(NOW - timedelta(minutes=5)).replace(tzinfo=None))) is None


def test_a_step_whose_capability_is_gone_keeps_the_plan_manual():
    assert (
        why(
            row(),
        )
        is None
    )
    assert (
        ineligible_reason(row(), now=NOW, max_age_minutes=30, completed=[], irreversible=[], unavailable={"files.read"})
        == "capability_unavailable"
    )


def test_recent_step_activity_keeps_an_old_plan_eligible():
    old = row(created_at=NOW - timedelta(hours=3))
    assert why(old) == "too_old"
    assert (
        ineligible_reason(
            old, now=NOW, max_age_minutes=30, completed=[], irreversible=[], last_activity=NOW - timedelta(minutes=2)
        )
        is None
    )
