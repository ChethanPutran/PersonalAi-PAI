"""Storage for the built-in notes plugin: a per-user note store backed by the database or by JSON files."""

from __future__ import annotations

import builtins
import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import delete, func, select

from pai.storage.models import NoteModel
from pai_trace.decorators import traced


class NoteError(ValueError):
    """A request the store refuses (not found, too big, over quota)."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _tags(tags: Any) -> list[str]:
    return [str(t).strip().lower()[:40] for t in (tags or []) if str(t).strip()][:20]


class NoteStore(Protocol):
    async def create(self, user_id: str, title: str, body: str, tags: builtins.list[str]) -> dict[str, Any]: ...
    async def get(self, user_id: str, note_id: str) -> dict[str, Any]: ...
    async def update(self, user_id: str, note_id: str, fields: dict[str, Any]) -> dict[str, Any]: ...
    async def delete(self, user_id: str, note_id: str) -> None: ...
    async def list(
        self, user_id: str, *, query: str = "", tag: str = "", limit: int = 20
    ) -> builtins.list[dict[str, Any]]: ...


def check_size(max_chars: int, **texts: Any) -> None:
    """The store enforces the per-note size itself, so a caller that skipped the capability's own check (a route, a
    script) cannot write an oversized note (ISS-0075)."""
    for name, value in texts.items():
        if isinstance(value, str) and len(value) > max_chars:
            raise NoteError(f"The {name} is too long (limit {max_chars} characters).")


def _match(n: dict[str, Any], query: str, tag: str) -> bool:
    if tag and tag.lower() not in n["tags"]:
        return False
    q = query.lower()
    return not q or q in n["title"].lower() or q in n["body"].lower() or any(q in t for t in n["tags"])


class DatabaseNoteStore:
    def __init__(self, session_factory: Any, *, max_notes: int, max_chars: int) -> None:
        self.sf, self.max_notes, self.max_chars = session_factory, max_notes, max_chars

    @staticmethod
    def _d(m: NoteModel) -> dict[str, Any]:
        return {
            "id": m.id,
            "title": m.title,
            "body": m.body,
            "tags": list(m.tags or []),
            "links": list(m.links or []),
            "created_at": m.created_at.isoformat(),
            "updated_at": m.updated_at.isoformat(),
        }

    @traced(
        "notes.create",
        attrs=lambda self, user_id, title, body, tags: {
            "storage": type(self).__name__,
            "body_chars": len(body or ""),
            "tag_count": len(tags or []),
        },
    )
    async def create(self, user_id: str, title: str, body: str, tags: builtins.list[str]) -> dict[str, Any]:
        check_size(self.max_chars, title=title, body=body)
        async with self.sf() as s:
            count = (
                await s.execute(select(func.count()).select_from(NoteModel).where(NoteModel.user_id == user_id))
            ).scalar_one()
            if count >= self.max_notes:
                raise NoteError(f"You have reached the limit of {self.max_notes} notes. Delete some first.")
            m = NoteModel(id=uuid.uuid4().hex[:16], user_id=user_id, title=title, body=body, tags=_tags(tags))
            s.add(m)
            await s.commit()
            await s.refresh(m)
            return self._d(m)

    async def _own(self, s: Any, user_id: str, note_id: str) -> NoteModel:
        m: NoteModel | None = await s.get(NoteModel, note_id)
        if m is None or m.user_id != user_id:  # someone else's note reads as not found
            raise NoteError("Note not found.")
        return m

    @traced("notes.get", attrs=lambda self, *a, **k: {"storage": type(self).__name__})
    async def get(self, user_id: str, note_id: str) -> dict[str, Any]:
        async with self.sf() as s:
            return self._d(await self._own(s, user_id, note_id))

    @traced(
        "notes.update",
        attrs=lambda self, user_id, note_id, fields: {"storage": type(self).__name__, "fields": sorted(fields)},
    )
    async def update(self, user_id: str, note_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        check_size(self.max_chars, title=fields.get("title"), body=fields.get("body"))
        async with self.sf() as s:
            m = await self._own(s, user_id, note_id)
            for k in ("title", "body"):
                if k in fields:
                    setattr(m, k, fields[k])
            if "tags" in fields:
                m.tags = _tags(fields["tags"])
            if "links" in fields:
                m.links = list(fields["links"])
            m.updated_at = datetime.now(UTC)
            await s.commit()
            await s.refresh(m)
            return self._d(m)

    @traced("notes.delete", attrs=lambda self, *a, **k: {"storage": type(self).__name__})
    async def delete(self, user_id: str, note_id: str) -> None:
        async with self.sf() as s:
            await self._own(s, user_id, note_id)
            await s.execute(delete(NoteModel).where(NoteModel.id == note_id, NoteModel.user_id == user_id))
            await s.commit()

    @traced(
        "notes.list",
        attrs=lambda self, user_id, *, query="", tag="", limit=20: {
            "storage": type(self).__name__,
            "has_query": bool(query),
            "has_tag": bool(tag),
            "limit": limit,
        },
        result=lambda out: {"result_count": len(out)},
    )
    async def list(
        self, user_id: str, *, query: str = "", tag: str = "", limit: int = 20
    ) -> builtins.list[dict[str, Any]]:
        async with self.sf() as s:
            stmt = select(NoteModel).where(NoteModel.user_id == user_id).order_by(NoteModel.updated_at.desc())
            rows = [self._d(m) for m in (await s.execute(stmt)).scalars()]
        return [n for n in rows if _match(n, query, tag)][:limit]


class FileNoteStore:
    """One JSON file per note: ``<files_dir>/<user>/<id>.json``. The user part is a sanitized directory name."""

    def __init__(self, root: str, *, max_notes: int, max_chars: int) -> None:
        self.root, self.max_notes, self.max_chars = Path(root), max_notes, max_chars

    def _dir(self, user_id: str) -> Path:
        d = self.root / re.sub(r"[^A-Za-z0-9_.-]", "_", user_id)[:100]
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _path(self, user_id: str, note_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{16}", note_id or ""):
            raise NoteError("Note not found.")
        return self._dir(user_id) / f"{note_id}.json"

    def _read(self, p: Path) -> dict[str, Any]:
        if not p.exists():
            raise NoteError("Note not found.")
        n: dict[str, Any] = json.loads(p.read_text("utf-8"))
        n.setdefault("links", [])
        return n

    @traced(
        "notes.create",
        attrs=lambda self, user_id, title, body, tags: {
            "storage": type(self).__name__,
            "body_chars": len(body or ""),
            "tag_count": len(tags or []),
        },
    )
    async def create(self, user_id: str, title: str, body: str, tags: builtins.list[str]) -> dict[str, Any]:
        check_size(self.max_chars, title=title, body=body)
        d = self._dir(user_id)
        if len(list(d.glob("*.json"))) >= self.max_notes:
            raise NoteError(f"You have reached the limit of {self.max_notes} notes. Delete some first.")
        n = {
            "id": uuid.uuid4().hex[:16],
            "title": title,
            "body": body,
            "tags": _tags(tags),
            "links": [],
            "created_at": _now(),
            "updated_at": _now(),
        }
        (d / f"{n['id']}.json").write_text(json.dumps(n, ensure_ascii=False), "utf-8")
        return n

    @traced("notes.get", attrs=lambda self, *a, **k: {"storage": type(self).__name__})
    async def get(self, user_id: str, note_id: str) -> dict[str, Any]:
        return self._read(self._path(user_id, note_id))

    @traced(
        "notes.update",
        attrs=lambda self, user_id, note_id, fields: {"storage": type(self).__name__, "fields": sorted(fields)},
    )
    async def update(self, user_id: str, note_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        check_size(self.max_chars, title=fields.get("title"), body=fields.get("body"))
        p = self._path(user_id, note_id)
        n = self._read(p)
        for k in ("title", "body"):
            if k in fields:
                n[k] = fields[k]
        if "tags" in fields:
            n["tags"] = _tags(fields["tags"])
        if "links" in fields:
            n["links"] = list(fields["links"])
        n["updated_at"] = _now()
        p.write_text(json.dumps(n, ensure_ascii=False), "utf-8")
        return n

    @traced("notes.delete", attrs=lambda self, *a, **k: {"storage": type(self).__name__})
    async def delete(self, user_id: str, note_id: str) -> None:
        p = self._path(user_id, note_id)
        self._read(p)
        p.unlink()

    @traced(
        "notes.list",
        attrs=lambda self, user_id, *, query="", tag="", limit=20: {
            "storage": type(self).__name__,
            "has_query": bool(query),
            "has_tag": bool(tag),
            "limit": limit,
        },
        result=lambda out: {"result_count": len(out)},
    )
    async def list(
        self, user_id: str, *, query: str = "", tag: str = "", limit: int = 20
    ) -> builtins.list[dict[str, Any]]:
        notes = [self._read(p) for p in self._dir(user_id).glob("*.json")]
        notes.sort(key=lambda n: n["updated_at"], reverse=True)
        return [n for n in notes if _match(n, query, tag)][:limit]


def build_note_store(cfg: Any, session_factory: Any) -> NoteStore:
    if str(getattr(cfg.storage, "value", cfg.storage)) == "files":
        return FileNoteStore(cfg.files_dir, max_notes=cfg.max_notes_per_user, max_chars=cfg.max_chars_per_note)
    return DatabaseNoteStore(session_factory, max_notes=cfg.max_notes_per_user, max_chars=cfg.max_chars_per_note)
