"""SQLite-backed long-term memory for user preferences and stable facts, scoped to a user."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import aiosqlite
from loguru import logger

from pai.config.models.memory import LongTermBackend, LongTermMemoryConfig
from pai.memory.models import MemoryRecord
from pai.memory.utils import _json_default, keyword_tokens, like_pattern
from pai.utils.sqlite_path import sqlite_path
from pai_trace.tracer import get_tracer


def _require_user(user_id: str | None) -> None:
    if not user_id:
        raise ValueError("user_id is required: memory reads are always scoped to one user")


class LongTermMemory:
    """
    Persistent structured memory for user preferences and stable facts.
    """

    def __init__(self, config: LongTermMemoryConfig) -> None:
        self.db_path = sqlite_path(config.db_url)
        self._conn: aiosqlite.Connection | None = None

    async def _check_connection(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("LongTermMemory is not initialized. Call initialize() first.")
        return self._conn

    async def initialize(self) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "long_term.initialize",
            db_path=str(self.db_path),
        ) as span:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = await aiosqlite.connect(str(self.db_path))
            await self._conn.execute("PRAGMA secure_delete = ON")  # a forgotten memory must not stay in free pages

            try:
                await self._conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS memories (
                        id TEXT PRIMARY KEY,
                        key TEXT NOT NULL,
                        value TEXT NOT NULL,
                        user_id TEXT,
                        importance REAL NOT NULL DEFAULT 0.5,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        metadata TEXT NOT NULL DEFAULT '{}'
                    )
                    """
                )
                # ── Migration: add user_id if the old schema lacks it ──
                await self._ensure_column("memories", "user_id", "TEXT")
                await self._ensure_column("memories", "importance", "REAL NOT NULL DEFAULT 0.5")

                await self._drop_global_key_unique()
                await self._conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_memories_user_key ON memories(user_id, key)"
                )
                await self._conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_memories_user
                    ON memories(user_id)
                    """
                )
                await self._conn.commit()
            except Exception as exc:
                span.set_error(f"{type(exc).__name__}: {exc}")
                raise

            logger.info("LongTermMemory initialized")

    async def _drop_global_key_unique(self) -> None:
        """Old databases declared ``key UNIQUE`` (one row per key for ALL users). Rebuild the table
        without it; uniqueness is per (user_id, key) via ``uq_memories_user_key``. Idempotent."""
        conn = await self._check_connection()
        cursor = await conn.execute("PRAGMA index_list(memories)")
        legacy = False
        for row in await cursor.fetchall():
            name, unique, origin = row[1], row[2], row[3]
            if not unique or origin != "u":  # origin 'u' = from a UNIQUE constraint
                continue
            info = await (await conn.execute(f"PRAGMA index_info({name})")).fetchall()
            if [c[2] for c in info] == ["key"]:
                legacy = True
        if not legacy:
            return
        logger.warning("Migrating memories: key was globally UNIQUE, making it unique per user")
        await conn.executescript(
            """
            BEGIN;
            ALTER TABLE memories RENAME TO memories_old;
            CREATE TABLE memories (
                id TEXT PRIMARY KEY,
                key TEXT NOT NULL,
                value TEXT NOT NULL,
                user_id TEXT,
                importance REAL NOT NULL DEFAULT 0.5,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                metadata TEXT NOT NULL DEFAULT '{}'
            );
            INSERT INTO memories (id, key, value, user_id, importance, created_at, updated_at, metadata)
                SELECT id, key, value, user_id, importance, created_at, updated_at, metadata FROM memories_old;
            DROP TABLE memories_old;
            COMMIT;
            """
        )

    async def _ensure_column(
        self,
        table: str,
        column: str,
        ddl_type: str,
    ) -> None:
        """Add [column] to [table] if it doesn't exist. Idempotent."""
        conn = await self._check_connection()
        cursor = await conn.execute(f"PRAGMA table_info({table})")
        cols = {row[1] for row in await cursor.fetchall()}
        if column not in cols:
            logger.warning(
                "Migrating {}.{}: adding missing column ({})",
                table,
                column,
                ddl_type,
            )
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}")

    async def set_preference(
        self,
        key: str,
        value: Any,
        *,
        user_id: str | None = None,
        importance: float = 0.8,
        metadata: dict[str, Any] | None = None,
    ) -> MemoryRecord:
        if not key:
            raise ValueError("Preference key cannot be empty")

        tracer = get_tracer()
        async with tracer.span(
            "long_term.set_preference",
            key=key,
            user_id=user_id,
            importance=importance,
        ) as span:
            conn = await self._check_connection()
            now = datetime.now(UTC)

            existing = await self.get_preference_record(key, user_id=user_id)

            t0 = time.perf_counter()
            try:
                if existing:
                    existing.content = value
                    existing.updated_at = now
                    existing.importance = max(0.0, min(1.0, importance))

                    await conn.execute(
                        """
                        UPDATE memories
                        SET value = ?, importance = ?, updated_at = ?, metadata = ?
                        WHERE id = ?
                        """,
                        (
                            json.dumps(value, default=_json_default),
                            existing.importance,
                            now.isoformat(),
                            json.dumps(metadata or existing.metadata, default=_json_default),
                            existing.id,
                        ),
                    )
                    await conn.commit()
                    span.set_attribute("was_update", True)
                    span.set_attribute("record_id", existing.id)
                    return existing

                record = MemoryRecord(
                    content=value,
                    memory_type="long_term",
                    user_id=user_id,
                    importance=importance,
                    metadata=metadata or {},
                )

                await conn.execute(
                    """
                    INSERT INTO memories (
                        id, key, value, user_id, importance,
                        created_at, updated_at, metadata
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.id,
                        key,
                        json.dumps(value, default=_json_default),
                        user_id,
                        record.importance,
                        record.created_at.isoformat(),
                        record.updated_at.isoformat(),
                        json.dumps(record.metadata, default=_json_default),
                    ),
                )
                await conn.commit()
                span.set_attribute("was_update", False)
                span.set_attribute("record_id", record.id)
                return record

            except Exception as exc:
                span.set_error(f"{type(exc).__name__}: {exc}")
                raise

            finally:
                span.set_attribute(
                    "duration_ms",
                    round((time.perf_counter() - t0) * 1000, 1),
                )

    async def get_preference(
        self,
        key: str,
        default: Any = None,
        *,
        user_id: str | None = None,
    ) -> Any:
        tracer = get_tracer()
        async with tracer.span(
            "long_term.get_preference",
            key=key,
            user_id=user_id,
        ) as span:
            record = await self.get_preference_record(key, user_id=user_id)
            span.set_attribute("found", record is not None)
            return default if record is None else record.content

    async def get_preference_record(
        self,
        key: str,
        *,
        user_id: str | None = None,
    ) -> MemoryRecord | None:
        tracer = get_tracer()
        async with tracer.span(
            "long_term.get_preference_record",
            key=key,
            user_id=user_id,
        ) as span:
            _require_user(user_id)
            conn = await self._check_connection()
            cursor = await conn.execute(
                "SELECT * FROM memories WHERE key = ? AND user_id = ?",
                (key, user_id),
            )

            row = await cursor.fetchone()
            span.set_attribute("found", row is not None)
            return None if row is None else self._row_to_record(row)

    async def get_relevant(
        self,
        query: str,
        limit: int = 10,
        *,
        user_id: str | None,
    ) -> list[MemoryRecord]:
        """One user's preferences whose key or value mentions any keyword of ``query``;
        falls back to their most important ones when the query has no keywords."""
        _require_user(user_id)
        tracer = get_tracer()
        async with tracer.span(
            "long_term.get_relevant",
            query_length=len(query),
            user_id=user_id,
            limit=limit,
        ) as span:
            t_conn = time.perf_counter()
            conn = await self._check_connection()
            span.set_attribute("connect_ms", round((time.perf_counter() - t_conn) * 1000, 1))
            tokens = keyword_tokens(query)
            span.set_attribute("keyword_count", len(tokens))
            t0 = time.perf_counter()
            if tokens:
                clause = " OR ".join("key LIKE ? ESCAPE '\\' OR value LIKE ? ESCAPE '\\'" for _ in tokens)
                params: list[Any] = []
                for t in tokens:
                    params += [like_pattern(t), like_pattern(t)]
                cursor = await conn.execute(
                    f"""
                    SELECT * FROM memories
                    WHERE user_id = ? AND ({clause})
                    ORDER BY importance DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (user_id, *params, limit * 3),
                )
            else:
                cursor = await conn.execute(
                    """
                    SELECT * FROM memories WHERE user_id = ?
                    ORDER BY importance DESC, updated_at DESC LIMIT ?
                    """,
                    (user_id, limit * 3),
                )
            span.set_attribute("execute_ms", round((time.perf_counter() - t0) * 1000, 1))
            t_fetch = time.perf_counter()
            rows = list(await cursor.fetchall())
            span.set_attribute("fetch_ms", round((time.perf_counter() - t_fetch) * 1000, 1))
            span.set_attribute("row_count", len(rows))
            records = [r for r in map(self._row_to_record, rows) if not r.metadata.get("quarantined")][:limit]
            span.set_attribute("result_count", len(records))
            span.set_attribute(
                "query_ms",
                round((time.perf_counter() - t0) * 1000, 1),
            )
            return records

    async def count_preferences(self, user_id: str) -> int:
        _require_user(user_id)
        conn = await self._check_connection()
        cursor = await conn.execute("SELECT COUNT(*) FROM memories WHERE user_id = ?", (user_id,))
        count_row = await cursor.fetchone()
        return int(count_row[0]) if count_row else 0

    async def store(
        self,
        data: dict[str, Any],
        *,
        user_id: str | None = None,
        importance: float = 0.5,
    ) -> MemoryRecord:
        key = data.get("key")
        if not key:
            raise ValueError("LongTermMemory.store() requires data['key']")

        # set_preference already traces; don't double-wrap
        return await self.set_preference(
            key,
            data.get("value", data),
            user_id=user_id,
            importance=importance,
            metadata=data.get("metadata", {}),
        )

    async def retrieve(
        self,
        query: dict[str, Any],
    ) -> list[MemoryRecord]:
        tracer = get_tracer()
        async with tracer.span(
            "long_term.retrieve",
            key_prefix=query.get("key_prefix", ""),
            user_id=query.get("user_id"),
        ) as span:
            key_prefix = query.get("key_prefix", "")
            user_id = query.get("user_id")
            _require_user(user_id)  # ISS-0059: a read is always scoped to one user, like the other stores
            limit = query.get("limit", 10)

            conn = await self._check_connection()
            pattern = f"{key_prefix}%"

            cursor = await conn.execute(
                """
                SELECT * FROM memories
                WHERE key LIKE ? AND user_id = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (pattern, user_id, limit),
            )

            rows = list(await cursor.fetchall())
            span.set_attribute("result_count", len(rows))
            return [self._row_to_record(row) for row in rows]

    async def set_importance(
        self,
        key: str,
        importance: float,
    ) -> None:
        tracer = get_tracer()
        async with tracer.span(
            "long_term.set_importance",
            key=key,
            importance=importance,
        ):
            conn = await self._check_connection()
            importance = max(0.0, min(1.0, importance))

            await conn.execute(
                """
                UPDATE memories
                SET importance = ?, updated_at = ?
                WHERE key = ?
                """,
                (
                    importance,
                    datetime.now(UTC).isoformat(),
                    key,
                ),
            )
            await conn.commit()

    async def consolidate(
        self,
        *,
        max_age_days: int = 30,
        min_importance: float = 0.2,
    ) -> int:
        tracer = get_tracer()
        async with tracer.span(
            "long_term.consolidate",
            max_age_days=max_age_days,
            min_importance=min_importance,
        ) as span:
            conn = await self._check_connection()
            cutoff = datetime.now(UTC).timestamp() - (max_age_days * 86400)

            cursor = await conn.execute("SELECT id, updated_at, importance FROM memories")
            rows = await cursor.fetchall()

            delete_ids = []
            for memory_id, updated_at, importance in rows:
                try:
                    timestamp = datetime.fromisoformat(updated_at).timestamp()
                except ValueError:
                    continue
                if timestamp < cutoff and importance < min_importance:
                    delete_ids.append(memory_id)

            if delete_ids:
                await conn.executemany(
                    "DELETE FROM memories WHERE id = ?",
                    [(memory_id,) for memory_id in delete_ids],
                )
                await conn.commit()

            span.set_attribute("removed", len(delete_ids))

            logger.info(
                "Long-term memory consolidated: {} removed",
                len(delete_ids),
            )
            removed = len(delete_ids)
            return removed

    def _row_to_record(self, row: Sequence[Any]) -> MemoryRecord:
        return MemoryRecord(
            id=row[0],
            memory_type="long_term",
            key=row[1],
            content=json.loads(row[2]),
            user_id=row[3],
            importance=row[4],
            created_at=datetime.fromisoformat(row[5]),
            updated_at=datetime.fromisoformat(row[6]),
            metadata=json.loads(row[7]),
        )

    async def forget_user(self, user_id: str) -> int:
        """Delete every preference and memory of one user (account deletion). Returns rows deleted."""
        if not user_id:
            raise ValueError("user_id is required")
        if self._conn is None:
            raise RuntimeError("LongTermMemory is not initialized")
        cursor = await self._conn.execute("DELETE FROM memories WHERE user_id = ?", (user_id,))
        await self._conn.commit()
        return int(cursor.rowcount or 0)

    async def all_for_user(self, user_id: str) -> list[MemoryRecord]:
        """Every fact of one user, oldest first (maintenance: who taught what)."""
        _require_user(user_id)
        conn = await self._check_connection()
        cursor = await conn.execute("SELECT * FROM memories WHERE user_id = ? ORDER BY created_at", (user_id,))
        return [self._row_to_record(row) for row in await cursor.fetchall()]

    async def delete(self, memory_id: str, *, user_id: str) -> bool:
        """Delete one fact of one user. ``False`` when there is no such row."""
        _require_user(user_id)
        conn = await self._check_connection()
        cursor = await conn.execute("DELETE FROM memories WHERE id = ? AND user_id = ?", (memory_id, user_id))
        await conn.commit()
        return bool(cursor.rowcount)

    async def shutdown(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None
        logger.info("LongTermMemory shutdown")


def create_long_term_memory(config: LongTermMemoryConfig) -> LongTermMemory:
    """Factory function to create a LongTermMemory instance."""

    if config.backend == LongTermBackend.SQLITE:
        return LongTermMemory(config)
    else:
        raise NotImplementedError(f"Long-term memory backend '{config.backend.value}' is not supported yet.")
