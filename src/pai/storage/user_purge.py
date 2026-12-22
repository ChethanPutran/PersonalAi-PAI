"""Delete a user's rows from every table that carries a ``user_id`` (account deletion, ISS-0092).

Some tables have a foreign key to ``users`` (the database cascades them), others only a plain ``user_id`` column
(tasks, consent grants, notes, watches, agent runs, plugin operations...) and stayed behind as orphans. This walks every
mapped table with a ``user_id`` column, children before parents, so nothing is forgotten when a table is added later.
The audit trail is kept on purpose: who did what must survive the account.
"""

from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from pai.storage.models import UserModel

#: Tables whose rows outlive the account (the audit trail).
KEEP_TABLES: frozenset[str] = frozenset({"audit_events", "plugin_audit", "users"})


def user_owned_tables() -> list[str]:
    """Names of the tables with a ``user_id`` column that a deleted account's rows are removed from, in delete order
    (children before the tables they reference)."""
    return [
        table.name
        for table in reversed(UserModel.metadata.sorted_tables)
        if "user_id" in table.c and table.name not in KEEP_TABLES
    ]


async def purge_user_rows(session: AsyncSession, user_id: str) -> dict[str, int]:
    """Delete the user's rows from every owned table; the caller commits. Returns rows deleted per table (non-zero only)."""
    removed: dict[str, int] = {}
    for name in user_owned_tables():
        table = UserModel.metadata.tables[name]
        result = await session.execute(delete(table).where(table.c.user_id == user_id))
        count = int(getattr(result, "rowcount", 0) or 0)
        if count:
            removed[name] = count
    return removed
