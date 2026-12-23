"""Admin Skills page: admin only, counts of the built-in skills, and nothing but totals of what people wrote."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pai.common.enums.skills import SkillRunStatus
from pai.storage.models import SkillModel, SkillOffModel, SkillRunModel

URL = "/api/v1/admin/skills"
SERVER_CHECK = "builtin.check-my-server"
PRIVATE = "Pay the secret supplier"


def _run(number: int, user: str, skill: str, status: SkillRunStatus) -> SkillRunModel:
    return SkillRunModel(
        id=f"run-{number}",
        user_id=user,
        skill_id=skill,
        skill_version=1,
        request_id=f"req-{number}",
        parameters={},
        status=status.value,
        started_at=datetime.now(UTC),
    )


def _store(harness: Any, *rows: Any) -> None:
    async def add() -> None:
        async with harness.ctx.database.session() as session:
            session.add_all(rows)
            await session.commit()

    harness.client.portal.call(add)


def test_only_an_admin_reads_it(harness: Any) -> None:
    assert harness.client.get(URL).status_code == 401
    assert harness.client.get(URL, headers=harness.user["h"]).status_code == 403


def test_counts_of_builtin_skills_and_only_totals_of_private_ones(harness: Any) -> None:
    empty = harness.client.get(URL, headers=harness.H).json()
    assert empty["own"] == {"users": 0, "runs": 0, "completed": 0, "failed": 0} and empty["own_skills"] == 0
    assert {s["runs"] for s in empty["builtin"]} == {0}

    done, failed = SkillRunStatus.COMPLETED, SkillRunStatus.FAILED
    _store(
        harness,
        _run(1, "u1", SERVER_CHECK, done),
        _run(2, "u1", SERVER_CHECK, failed),
        _run(3, "u2", SERVER_CHECK, SkillRunStatus.STOPPED),
        _run(4, "u2", "mine", done),
        SkillOffModel(user_id="u3", skill_id=SERVER_CHECK),
        SkillModel(id="mine", user_id="u2", slug="pay", name=PRIVATE, kind="procedure", forked_from=SERVER_CHECK),
    )
    answer = harness.client.get(URL, headers=harness.H)
    data = answer.json()
    row = next(s for s in data["builtin"] if s["id"] == SERVER_CHECK)
    keys = ("users", "runs", "completed", "failed", "switched_off", "copies")
    assert tuple(row[k] for k in keys) == (2, 3, 1, 1, 1, 1)
    assert data["own"] == {"users": 1, "runs": 1, "completed": 1, "failed": 0} and data["own_skills"] == 1
    assert PRIVATE not in answer.text and "u2" not in answer.text
