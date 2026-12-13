"""Where agent runs are saved so a restart does not lose them.

The runtime talks to the small ``AgentStore`` protocol; production uses ``SqlAgentStore`` (table
``agent_runs``), tests use ``MemoryAgentStore``. A record is a plain dict (see ``record_of``): the run's
spec and progress plus its last events, enough to show it, and to seed the loop again when it is resumed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

from loguru import logger
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

MAX_SAVED_EVENTS = 300


class AgentStore(Protocol):
    async def save(self, record: dict[str, Any]) -> None: ...
    async def load_all(self, limit: int = 500) -> list[dict[str, Any]]: ...
    async def delete(self, agent_id: str) -> None: ...
    async def delete_finished_before(self, cutoff: datetime) -> int: ...


TERMINAL_STATES = ("completed", "failed", "cancelled")


class MemoryAgentStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def save(self, record: dict[str, Any]) -> None:
        self.rows[record["id"]] = dict(record)

    async def load_all(self, limit: int = 500) -> list[dict[str, Any]]:
        return list(self.rows.values())[:limit]

    async def delete(self, agent_id: str) -> None:
        self.rows.pop(agent_id, None)

    async def delete_finished_before(self, cutoff: datetime) -> int:
        old = [
            i
            for i, r in self.rows.items()
            if str(r.get("state")) in TERMINAL_STATES
            and (_dt(r.get("finished_at") or r.get("created_at")) or cutoff) < cutoff
        ]
        for i in old:
            self.rows.pop(i, None)
        return len(old)


def _dt(value: Any) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


class SqlAgentStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def save(self, record: dict[str, Any]) -> None:
        from pai.storage.models import AgentRunModel

        try:
            async with self._sf() as session:
                row = await session.get(AgentRunModel, record["id"])
                if row is None:
                    row = AgentRunModel(id=record["id"], user_id=record["user_id"])
                    session.add(row)
                for key in (
                    "session_id",
                    "name",
                    "state",
                    "spec",
                    "tools",
                    "steps",
                    "result",
                    "error",
                    "pause_reason",
                    "events",
                    "last_seq",
                ):
                    setattr(row, key, record.get(key))
                row.events = list(record.get("events") or [])[-MAX_SAVED_EVENTS:]
                row.created_at = _dt(record.get("created_at")) or row.created_at
                row.started_at = _dt(record.get("started_at"))
                row.finished_at = _dt(record.get("finished_at"))
                row.updated_at = datetime.now(UTC)
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - saving is best-effort: the run itself must go on
            logger.warning("agent {} not saved: {}", record.get("id"), exc)

    async def load_all(self, limit: int = 500) -> list[dict[str, Any]]:
        from pai.storage.models import AgentRunModel

        async with self._sf() as session:
            rows = (
                (await session.execute(select(AgentRunModel).order_by(AgentRunModel.created_at.desc()).limit(limit)))
                .scalars()
                .all()
            )
        return [
            {
                "id": r.id,
                "user_id": r.user_id,
                "session_id": r.session_id,
                "name": r.name,
                "state": r.state,
                "spec": r.spec or {},
                "tools": r.tools or [],
                "steps": r.steps or 0,
                "result": r.result,
                "error": r.error,
                "pause_reason": r.pause_reason,
                "events": r.events or [],
                "last_seq": r.last_seq or 0,
                "created_at": r.created_at,
                "started_at": r.started_at,
                "finished_at": r.finished_at,
            }
            for r in rows
        ]

    async def delete(self, agent_id: str) -> None:
        from pai.storage.models import AgentRunModel

        async with self._sf() as session:
            row = await session.get(AgentRunModel, agent_id)
            if row is not None:
                await session.delete(row)
                await session.commit()

    async def delete_finished_before(self, cutoff: datetime) -> int:
        """Drop finished runs (completed, failed, cancelled) that ended before `cutoff`. Running ones are never touched."""
        from pai.storage.models import AgentRunModel

        async with self._sf() as session:
            res = await session.execute(
                sql_delete(AgentRunModel).where(
                    AgentRunModel.state.in_(TERMINAL_STATES),
                    func.coalesce(AgentRunModel.finished_at, AgentRunModel.created_at) < cutoff,
                )
            )
            await session.commit()
            return int(getattr(res, "rowcount", 0) or 0)
