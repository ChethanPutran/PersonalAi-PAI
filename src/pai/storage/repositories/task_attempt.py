"""DB-backed record of task attempts (``task_attempts`` table)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.storage.models import TaskAttemptModel


def _view(r: TaskAttemptModel, *, with_output: bool = True) -> dict[str, Any]:
    out = {
        "id": r.id,
        "task_id": r.task_id,
        "request_id": r.request_id,
        "spec_id": r.spec_id,
        "stage": r.stage,
        "capability": r.capability,
        "attempt": r.attempt,
        "status": r.status,
        "failure_class": r.failure_class,
        "may_have_run": r.may_have_run,
        "error": r.error,
        "executor_id": r.executor_id,
        "device_id": r.device_id,
        "output_hash": r.output_hash,
        "output_bytes": r.output_bytes,
        "output_truncated": r.output_truncated,
        "started_at": r.started_at,
        "ended_at": r.ended_at,
    }
    if with_output:
        out["output"] = r.output
    return out


class TaskAttemptRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    async def record(self, values: dict[str, Any]) -> None:
        async with self.session_factory() as session:
            session.add(TaskAttemptModel(**values))
            await session.commit()

    async def for_task(self, task_id: str, *, user_id: str | None = None) -> list[dict[str, Any]]:
        async with self.session_factory() as session:
            stmt = (
                select(TaskAttemptModel)
                .where(TaskAttemptModel.task_id == task_id)
                .order_by(TaskAttemptModel.attempt, TaskAttemptModel.ended_at)
            )
            if user_id is not None:
                stmt = stmt.where(TaskAttemptModel.user_id == user_id)
            return [_view(r) for r in (await session.execute(stmt)).scalars().all()]

    async def for_request(
        self, request_id: str, *, user_id: str | None = None, with_output: bool = False
    ) -> list[dict[str, Any]]:
        async with self.session_factory() as session:
            stmt = (
                select(TaskAttemptModel)
                .where(TaskAttemptModel.request_id == request_id)
                .order_by(TaskAttemptModel.ended_at)
            )
            if user_id is not None:
                stmt = stmt.where(TaskAttemptModel.user_id == user_id)
            return [_view(r, with_output=with_output) for r in (await session.execute(stmt)).scalars().all()]

    async def latest_completed_outputs(
        self, request_id: str | Sequence[str], *, user_id: str, stage: int = 1
    ) -> dict[str, dict[str, Any]]:
        """spec id -> the newest COMPLETED attempt's output (with its hash, runtime task and device) of one stage, for
        reuse after a restart or by a later stage. ``request_id`` may be several ids: the runs of one goal (the original
        and each resume get their own request id). An attempt whose output was too big to keep is not reusable: it is
        left out."""
        ids = [request_id] if isinstance(request_id, str) else list(request_id)
        found: list[dict[str, Any]] = []
        for rid in ids:
            found.extend(await self.for_request(rid, user_id=user_id, with_output=True))
        out: dict[str, dict[str, Any]] = {}
        for r in sorted(found, key=lambda a: a["ended_at"]):  # oldest first: the newest wins
            if r["stage"] == stage and r["status"] == "completed" and r["spec_id"] and not r["output_truncated"]:
                out[r["spec_id"]] = {
                    "output": r["output"],
                    "output_hash": r["output_hash"],
                    "task_id": r["task_id"],
                    "attempt": r["attempt"],
                    "device_id": r["device_id"],
                }
        return out
