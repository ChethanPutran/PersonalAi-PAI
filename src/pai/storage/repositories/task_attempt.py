"""DB-backed record of task attempts (``task_attempts`` table)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from pai.storage.models import TaskAttemptModel


def _view(r: TaskAttemptModel, *, with_output: bool = True) -> Dict[str, Any]:
    out = {
        "id": r.id, "task_id": r.task_id, "request_id": r.request_id, "spec_id": r.spec_id, "stage": r.stage,
        "capability": r.capability, "attempt": r.attempt, "status": r.status, "failure_class": r.failure_class,
        "may_have_run": r.may_have_run, "error": r.error, "executor_id": r.executor_id, "device_id": r.device_id,
        "output_hash": r.output_hash, "output_bytes": r.output_bytes, "output_truncated": r.output_truncated,
        "started_at": r.started_at, "ended_at": r.ended_at,
    }
    if with_output:
        out["output"] = r.output
    return out


class TaskAttemptRepository:
    def __init__(self, session_factory: async_sessionmaker) -> None:
        self.session_factory = session_factory

    async def record(self, values: Dict[str, Any]) -> None:
        async with self.session_factory() as session:
            session.add(TaskAttemptModel(**values))
            await session.commit()

    async def for_task(self, task_id: str, *, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        async with self.session_factory() as session:
            stmt = select(TaskAttemptModel).where(TaskAttemptModel.task_id == task_id).order_by(
                TaskAttemptModel.attempt, TaskAttemptModel.ended_at)
            if user_id is not None:
                stmt = stmt.where(TaskAttemptModel.user_id == user_id)
            return [_view(r) for r in (await session.execute(stmt)).scalars().all()]

    async def for_request(self, request_id: str, *, user_id: Optional[str] = None,
                          with_output: bool = False) -> List[Dict[str, Any]]:
        async with self.session_factory() as session:
            stmt = select(TaskAttemptModel).where(TaskAttemptModel.request_id == request_id).order_by(
                TaskAttemptModel.ended_at)
            if user_id is not None:
                stmt = stmt.where(TaskAttemptModel.user_id == user_id)
            return [_view(r, with_output=with_output) for r in (await session.execute(stmt)).scalars().all()]

    async def latest_completed_outputs(self, request_id: str, *, user_id: str, stage: int = 1) -> Dict[str, Dict[str, Any]]:
        """spec id -> the newest COMPLETED attempt's output (with its hash) of one stage of a request, for reuse after a
        restart or by a later stage. An attempt whose output was too big to keep is not reusable: it is left out."""
        out: Dict[str, Dict[str, Any]] = {}
        for r in await self.for_request(request_id, user_id=user_id, with_output=True):     # oldest first: newest wins
            if r["stage"] == stage and r["status"] == "completed" and r["spec_id"] and not r["output_truncated"]:
                out[r["spec_id"]] = {"output": r["output"], "output_hash": r["output_hash"], "task_id": r["task_id"],
                                     "attempt": r["attempt"]}
        return out
