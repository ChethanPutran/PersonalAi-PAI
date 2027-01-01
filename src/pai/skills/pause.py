"""A skill that stops at a checkpoint and goes on when the user says so (PAI-ORCH-023 5.3).

Nothing waits in memory. A checkpoint ENDS the request: its record keeps the outline and what the steps returned, and the
run is marked ``waiting``. "Continue" is a new, ordinary request that starts from that record, so approvals, usage limits,
Stop and a server restart work as for any other. No approval is carried over.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.common.enums.skills import SkillRunStatus
from pai.planning.strategies.hierarchical import said_entries
from pai.planning.strategies.outline import Outline
from pai.plans.resume import restore_step_results
from pai.skills.run import LAUNCH_RECORD_KEY, WAITING_RECORD_KEY, WAVE_RECORD_KEY, PausedRun, SkillLaunch
from pai.storage.models import SkillRunModel
from pai.storage.repositories.skill import SkillRepository


class PlanRows(Protocol):
    """The plan records of a request (``PlanRepository``)."""

    async def list_for_goal(self, goal_id: str, *, user_id: str | None = None) -> list[dict[str, Any]]: ...


class StepOutputs(Protocol):
    """The stored outputs of finished tasks (``TaskAttemptRepository``)."""

    async def latest_completed_outputs(
        self, request_id: list[str], *, user_id: str, stage: int
    ) -> dict[str, dict[str, Any]]: ...


class PauseError(Exception):
    """The paused run cannot go on; the message is for the user."""


@dataclass(frozen=True)
class SkillPauses:
    """The runs that wait for their user."""

    sessions: async_sessionmaker[AsyncSession]
    plans: PlanRows | None
    outputs: StepOutputs | None

    async def find(self, user_id: str, session_id: str | None, skill_id: str | None = None) -> SkillRunModel | None:
        """The run that waits: of this skill, or else of this chat (the newest)."""
        async with self.sessions() as session:
            return await SkillRepository(session).waiting_run(user_id, session_id=session_id, skill_id=skill_id)

    async def expire(self, hours: int) -> None:
        """End the runs nobody answered for ``hours``."""
        async with self.sessions.begin() as session:
            await SkillRepository(session).stop_waiting_since(datetime.now(UTC) - timedelta(hours=hours))

    async def claim(self, run_id: str, status: SkillRunStatus, *, session_id: str | None = None) -> bool:
        """Move a waiting run on. False when another answer (a second tap) already did."""
        async with self.sessions.begin() as session:
            return await SkillRepository(session).claim_waiting(run_id, status, session_id=session_id)

    async def load(self, run: SkillRunModel) -> PausedRun:
        """Everything the run needs to go on, from its plan records."""
        rows = await self.plans.list_for_goal(run.request_id, user_id=run.user_id) if self.plans else []
        record = next((r["extra"] for r in reversed(rows) if WAITING_RECORD_KEY in (r["extra"] or {})), None)
        if record is None or self.outputs is None:
            raise PauseError("What this run did before is no longer kept, so it cannot go on. Start it again.")
        outline = Outline.model_validate(record["outline"]).check()
        return PausedRun(
            launch=SkillLaunch.model_validate(record[LAUNCH_RECORD_KEY]),
            outline=outline,
            step=int(record[WAITING_RECORD_KEY]),
            wave=int(record[WAVE_RECORD_KEY]),
            results=[
                *await restore_step_results(
                    rows, self.outputs, goal_id=run.request_id, user_id=run.user_id, outline=outline
                ),
                *said_entries(record),
            ],
        )
