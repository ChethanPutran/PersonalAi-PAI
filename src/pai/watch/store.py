"""SQL storage for watches (table ``watches``)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_DT = ("created_at", "last_checked_at", "finished_at", "expires_at")
_COLS = ("user_id", "device_id", "name", "spec", "status", "condition", "sample", "last_event", "flags")


def _aware(d: Any) -> Any:
    return d.replace(tzinfo=UTC) if isinstance(d, datetime) and d.tzinfo is None else d


class SqlWatchStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def save(self, record: dict[str, Any]) -> None:
        from pai.storage.models import WatchModel

        try:
            async with self._sf() as session:
                row = await session.get(WatchModel, record["id"])
                if row is None:
                    row = WatchModel(id=record["id"], user_id=record["user_id"], device_id=record["device_id"])
                    session.add(row)
                for k in _COLS:
                    setattr(row, k, record.get(k))
                for k in _DT:
                    setattr(row, k, record.get(k))
                await session.commit()
        # a failed save must not lose the in-memory watch
        except Exception as exc:  # noqa: BLE001 - boundary: logged, watch kept in memory
            logger.warning("watch {} not saved: {}", record.get("id"), exc)

    async def load_all(self, limit: int = 1000) -> list[dict[str, Any]]:
        from pai.storage.models import WatchModel

        async with self._sf() as session:
            rows = (
                (await session.execute(select(WatchModel).order_by(WatchModel.created_at.desc()).limit(limit)))
                .scalars()
                .all()
            )
        out = []
        for r in rows:
            rec = {"id": r.id, **{k: getattr(r, k) for k in _COLS}, **{k: _aware(getattr(r, k)) for k in _DT}}
            rec["spec"], rec["sample"], rec["flags"] = rec["spec"] or {}, rec["sample"] or {}, rec["flags"] or {}
            out.append(rec)
        return out

    async def delete(self, watch_id: str) -> None:
        from pai.storage.models import WatchModel

        async with self._sf() as session:
            row = await session.get(WatchModel, watch_id)
            if row is not None:
                await session.delete(row)
                await session.commit()
