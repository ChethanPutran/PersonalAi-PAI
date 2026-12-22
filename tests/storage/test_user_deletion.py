"""ISS-0092 / ISS-0185: deleting a user leaves no rows behind and does not hit IntegrityError (SQLite)."""

from sqlalchemy import select, text

from pai.config.models.database import DatabaseConfig
from pai.storage.database import Database
from pai.storage.models import DeviceModel, NoteModel, UserModel
from pai.storage.user_purge import KEEP_TABLES, purge_user_rows, user_owned_tables


def test_owned_tables_cover_the_ones_without_a_foreign_key():
    owned = set(user_owned_tables())
    assert {"tasks", "consent_grants", "notes", "watches", "agent_runs", "plugin_operations"} <= owned
    assert not owned & KEEP_TABLES


async def test_purge_removes_only_the_deleted_users_rows(session_factory):
    async with session_factory() as s:
        s.add_all([NoteModel(id="n1", user_id="u1", title="a"), NoteModel(id="n2", user_id="u2", title="b")])
        await s.commit()
        removed = await purge_user_rows(s, "u1")
        await s.commit()
        assert removed == {"notes": 1}
        assert [n.id for n in (await s.execute(select(NoteModel))).scalars()] == ["n2"]


async def test_sqlite_enforces_foreign_keys_and_a_user_with_devices_can_be_deleted(tmp_path):
    db = Database(DatabaseConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'fk.db'}"))
    from pai.storage.database import Base

    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar() == 1
    async with db.session() as s:
        s.add(UserModel(id="u1", email="a@example.com", hashed_password="x"))
        await s.flush()
        s.add(DeviceModel(id="d1", user_id="u1", name="phone", device_type="mobile", platform="android"))
        s.add(NoteModel(id="n1", user_id="u1", title="a"))
        await s.commit()
    async with db.session() as s:
        await s.execute(text("DELETE FROM users WHERE id = 'u1'"))  # was an IntegrityError (SET NULL on NOT NULL)
        await s.commit()
        assert (await s.execute(select(DeviceModel))).first() is None  # the database cascaded it
        assert (await s.execute(select(NoteModel))).first() is not None  # no FK: stays until purged
        await purge_user_rows(s, "u1")
        await s.commit()
        assert (await s.execute(select(NoteModel))).first() is None
    await db.engine.dispose()
