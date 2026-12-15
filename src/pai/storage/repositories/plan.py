"""DB-backed store of plans (``plans`` table). Every method is best-effort for callers that must not fail a request
because of bookkeeping: they catch and log; the repository itself raises normally."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pai.storage.models import PlanModel

LIVE = ("created", "executing")
FINAL = ("completed", "failed", "cancelled", "superseded")


def _view(row: PlanModel) -> dict[str, Any]:
    return {
        "id": row.id,
        "goal_id": row.goal_id,
        "user_id": row.user_id,
        "session_id": row.session_id,
        "parent_plan_id": row.parent_plan_id,
        "version": row.version,
        "stage": row.stage,
        "kind": row.kind,
        "status": row.status,
        "goal": row.goal,
        "tasks": row.tasks,
        "outcome": row.outcome,
        "extra": row.extra,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


class PlanRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    async def create(self, values: dict[str, Any]) -> None:
        now = datetime.now(UTC)
        async with self.session_factory() as session:
            session.add(PlanModel(**values, created_at=now, updated_at=now))
            await session.commit()

    async def set_status(self, plan_id: str, status: str, outcome: dict[str, Any] | None = None) -> bool:
        """Move a plan to ``status``. A plan that already ended is never moved again (a late "interrupted" must not
        overwrite "completed"): returns False then, or when there is no such plan."""
        values: dict[str, Any] = {"status": status, "updated_at": datetime.now(UTC)}
        if outcome is not None:
            values["outcome"] = outcome
        async with self.session_factory() as session:
            res = await session.execute(
                update(PlanModel).where(PlanModel.id == plan_id, PlanModel.status.notin_(FINAL)).values(**values)
            )
            await session.commit()
            return bool(cast("CursorResult[Any]", res).rowcount)

    async def claim_failed(self, plan_id: str) -> bool:
        """Move a ``failed`` plan to ``superseded``: a "try again" rerun replaces it (PAI-ORCH-035 4.3). Conditional, so
        two retries cannot both rerun it; False when it is no longer ``failed``. Its outcome is kept."""
        async with self.session_factory() as session:
            res = await session.execute(
                update(PlanModel)
                .where(PlanModel.id == plan_id, PlanModel.status == "failed")
                .values(status="superseded", updated_at=datetime.now(UTC))
            )
            await session.commit()
            return bool(cast("CursorResult[Any]", res).rowcount)

    async def get(self, plan_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        async with self.session_factory() as session:
            row = await session.get(PlanModel, plan_id)
            if row is None or (user_id is not None and row.user_id != user_id):
                return None
            return _view(row)

    async def list_for_goal(self, goal_id: str, *, user_id: str | None = None) -> list[dict[str, Any]]:
        async with self.session_factory() as session:
            stmt = select(PlanModel).where(PlanModel.goal_id == goal_id).order_by(PlanModel.created_at)
            if user_id is not None:
                stmt = stmt.where(PlanModel.user_id == user_id)
            return [_view(r) for r in (await session.execute(stmt)).scalars().all()]

    async def list_recent(self, user_id: str, *, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        async with self.session_factory() as session:
            stmt = select(PlanModel).where(PlanModel.user_id == user_id)
            if status:
                stmt = stmt.where(PlanModel.status == status)
            stmt = stmt.order_by(PlanModel.created_at.desc()).limit(max(1, min(limit, 200)))
            return [_view(r) for r in (await session.execute(stmt)).scalars().all()]

    async def mark_live_interrupted(self) -> int:
        """At startup: a plan still ``executing`` belongs to a process that no longer exists."""
        async with self.session_factory() as session:
            res = await session.execute(
                update(PlanModel)
                .where(PlanModel.status.in_(LIVE))
                .values(status="interrupted", updated_at=datetime.now(UTC))
            )
            await session.commit()
            return int(cast("CursorResult[Any]", res).rowcount or 0)

    async def interrupt_live(self) -> list[str]:
        """Like ``mark_live_interrupted`` but returns the ids it moved (oldest first), so a startup pass knows exactly
        which plans THIS restart interrupted."""
        async with self.session_factory() as session:
            rows = (
                (
                    await session.execute(
                        select(PlanModel).where(PlanModel.status.in_(LIVE)).order_by(PlanModel.created_at)
                    )
                )
                .scalars()
                .all()
            )
            ids = [r.id for r in rows]
            if ids:
                await session.execute(
                    update(PlanModel)
                    .where(PlanModel.id.in_(ids), PlanModel.status.in_(LIVE))
                    .values(status="interrupted", updated_at=datetime.now(UTC))
                )
                await session.commit()
            return ids
