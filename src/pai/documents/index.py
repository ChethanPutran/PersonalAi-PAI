"""The user's document index: text chunks the user's DEVICES extracted from files they allowed.

Design rules
  * Devices extract and chunk; the backend only stores, embeds and searches (raw files never leave the device).
  * Per user, tagged with the device and path. A device can only write/remove its own chunks.
  * The BOUNDARY is enforced at query time too, from the device's CURRENT plugin settings (allowed / denied
    folders), so a stale chunk of a folder the user later removed can never be returned.
  * Chunk text is untrusted data: it is only ever shown to the model inside a boundary-wrapped block
    (see document.search) and never becomes memory, a preference or an instruction.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pai.observability.decorators import traced
from pai.plugins.config_schema import path_policy

MAX_CHUNK_CHARS = 2000
MAX_CHUNKS_PER_FILE = 2000
MAX_CHUNKS_PER_REQUEST = 500
MAX_CHUNKS_PER_USER = 200_000
FILES_PLUGIN_IDS = (
    "files",
    "files_android",
    "files_server",
)  # Linux desktop, Android and server-device ids of the files plugin
SERVER_DEVICE_ID = "server"  # files the user uploaded to the backend itself (no device, no folders)


class IndexError_(ValueError):
    """A request the index refuses (too big, over quota, bad shape)."""


@dataclass
class Chunk:
    text: str
    page: int | None = None


@dataclass
class IndexedFile:
    path: str
    mtime: float = 0.0
    size: int = 0
    chunks: list[Chunk] = field(default_factory=list)
    #: 0 = replace the file's chunks with these. N > 0 = APPEND these as chunks N, N+1, ... and keep the ones already
    #: there (a long file sent in parts: the first part has start 0, the next ones continue where it ended).
    start: int = 0


def _norm(p: str) -> str:
    return str(Path(p).expanduser().resolve(strict=False))


def _inside(path: Path, roots: Iterable[Path]) -> bool:
    return any(path == r or r in path.parents for r in roots)


def allowed_by_policy(path: str, policy: Mapping[str, Any]) -> bool:
    """Is this file inside the device's current allowed folders and outside every denied one?"""
    target = Path(path).expanduser().resolve(strict=False)
    denied = [Path(d).expanduser().resolve(strict=False) for d in policy.get("denied") or []]
    if _inside(target, denied):
        # a more specific allowed root inside a denied folder wins (same rule as the file plugins)
        allowed = [Path(a).expanduser().resolve(strict=False) for a in policy.get("allowed") or []]
        specific = [a for a in allowed if any(d == a or d in a.parents for d in denied)]
        return _inside(target, specific)
    allowed = [Path(a).expanduser().resolve(strict=False) for a in policy.get("allowed") or []]
    return bool(allowed) and _inside(target, allowed)


def chunk_id(user_id: str, device_id: str, path: str, ordinal: int) -> str:
    # sha256 since 2026-12-14 (was sha1). An id is only an upsert key: a file's chunks are removed by metadata before it is
    # indexed again, so chunks stored under the old ids need no migration.
    return hashlib.sha256(f"{user_id}\x00{device_id}\x00{path}\x00{ordinal}".encode()).hexdigest()


class DocumentIndex:
    def __init__(self, store: Any) -> None:
        self._store = store  # a VectorStore on its own collection
        self._ready = False

    @property
    def store(self) -> Any:
        return self._store

    async def ready(self) -> None:
        """Open the collection on first use (the embedding model itself loads later still, on first embed)."""
        if not self._ready:
            self._ready = True
            if getattr(self._store, "client", None) is None and getattr(self._store, "collection", None) is None:
                await self._store.initialize()

    # ---------------------------------------------------------------- write

    @traced(
        "document_index.replace_files",
        attrs=lambda self, user_id, device_id, files, *a, **k: {"device_id": device_id, "file_count": len(files)},
    )
    async def replace_files(
        self, user_id: str, device_id: str, files: Sequence[IndexedFile], *, policy: Mapping[str, Any] | None = None
    ) -> dict[str, int]:
        """Replace each file's chunks (or, with ``start`` > 0, append the next part of one). Files outside the
        device's current boundary are refused (counted)."""
        await self.ready()
        total = sum(len(f.chunks) for f in files)
        if total > MAX_CHUNKS_PER_REQUEST:
            raise IndexError_(f"at most {MAX_CHUNKS_PER_REQUEST} chunks per request")
        if await self.count(user_id) + total > MAX_CHUNKS_PER_USER:
            raise IndexError_("the document index is full; clear some of it first")
        stored = skipped = 0
        for f in files:
            path = _norm(f.path)
            if policy is not None and not allowed_by_policy(path, policy):
                skipped += 1
                continue
            if f.start < 0 or f.start + len(f.chunks) > MAX_CHUNKS_PER_FILE:
                raise IndexError_(f"{f.path}: more than {MAX_CHUNKS_PER_FILE} chunks")
            if f.start == 0:
                await self.store.delete_by_metadata(
                    {"$and": [{"user_id": user_id}, {"device_id": device_id}, {"path": path}]}
                )
            texts, metas, ids = [], [], []
            for i, c in enumerate(f.chunks, f.start):
                text = c.text.replace("\x00", " ").strip()[:MAX_CHUNK_CHARS]
                if not text:
                    continue
                texts.append(text)
                metas.append(
                    {
                        "user_id": user_id,
                        "device_id": device_id,
                        "path": path,
                        "ordinal": i,
                        "page": c.page if c.page is not None else -1,
                        "mtime": float(f.mtime),
                        "size": int(f.size),
                    }
                )
                ids.append(chunk_id(user_id, device_id, path, i))
            await self.store.add_documents(texts, metas, ids)
            stored += len(texts)
        return {"chunks_stored": stored, "files_skipped": skipped}

    @traced(
        "document_index.append_chunks",
        attrs=lambda self, user_id, device_id, path, start, chunks, *a, **k: {
            "device_id": device_id,
            "chunk_count": len(chunks),
        },
    )
    async def append_chunks(
        self,
        user_id: str,
        device_id: str,
        path: str,
        start: int,
        chunks: Sequence[Chunk],
        *,
        mtime: float = 0.0,
        size: int = 0,
    ) -> int:
        """Add chunks number ``start``... of one file WITHOUT touching the ones already there (long files are
        indexed in batches so they can be stopped part way). Call ``remove`` first to re-index a file."""
        await self.ready()
        path = _norm(path)
        texts, metas, ids = [], [], []
        for i, c in enumerate(chunks, start):
            text = c.text.replace("\x00", " ").strip()[:MAX_CHUNK_CHARS]
            if not text:
                continue
            texts.append(text)
            metas.append(
                {
                    "user_id": user_id,
                    "device_id": device_id,
                    "path": path,
                    "ordinal": i,
                    "page": c.page if c.page is not None else -1,
                    "mtime": float(mtime),
                    "size": int(size),
                }
            )
            ids.append(chunk_id(user_id, device_id, path, i))
        added: int = await self.store.add_documents(texts, metas, ids)
        return added

    @traced(
        "document_index.remove",
        attrs=lambda self, user_id, device_id, *, paths=(), **k: {"device_id": device_id, "path_count": len(paths)},
    )
    async def remove(
        self, user_id: str, device_id: str, *, paths: Sequence[str] = (), prefix: str | None = None
    ) -> int:
        """Remove files' chunks (exact paths, a folder prefix, or everything of that device)."""
        await self.ready()
        base = [{"user_id": user_id}, {"device_id": device_id}]
        removed = 0
        if not paths and not prefix:
            deleted_all: int = await self.store.delete_by_metadata({"$and": base})
            return deleted_all
        for p in paths:
            removed += await self.store.delete_by_metadata({"$and": [*base, {"path": _norm(p)}]})
        if prefix:
            root = _norm(prefix)
            rows = await self.store.get_by_metadata({"$and": base}, limit=100_000)
            ids = [
                r["id"]
                for r in rows
                if r["metadata"].get("path") == root
                or str(r["metadata"].get("path", "")).startswith(root.rstrip("/") + "/")
            ]
            if ids:
                removed += await self.store.delete_many(ids)
        return removed

    # ---------------------------------------------------------------- read

    async def count(self, user_id: str, device_id: str | None = None) -> int:
        await self.ready()
        where: dict[str, Any] = (
            {"user_id": user_id} if device_id is None else {"$and": [{"user_id": user_id}, {"device_id": device_id}]}
        )
        return await self.store.count(where=where) if hasattr(self.store, "count") else 0

    async def status(self, user_id: str, device_id: str) -> dict[str, Any]:
        await self.ready()
        rows = await self.store.get_by_metadata(
            {"$and": [{"user_id": user_id}, {"device_id": device_id}]}, limit=100_000
        )
        files = {r["metadata"].get("path") for r in rows}
        return {
            "device_id": device_id,
            "chunks": len(rows),
            "files": len(files),
            "last_mtime": max((r["metadata"].get("mtime") or 0 for r in rows), default=0),
        }

    async def indexed_files(self, user_id: str, device_id: str) -> dict[str, dict[str, float]]:
        """path -> {mtime, size}: lets a device index only what changed."""
        await self.ready()
        rows = await self.store.get_by_metadata(
            {"$and": [{"user_id": user_id}, {"device_id": device_id}]}, limit=100_000
        )
        return {
            r["metadata"]["path"]: {"mtime": r["metadata"].get("mtime", 0), "size": r["metadata"].get("size", 0)}
            for r in rows
            if r["metadata"].get("path")
        }

    @traced(
        "document_index.search",
        attrs=lambda self, user_id, query, *, limit=5, **k: {"limit": limit, "query_chars": len(query or "")},
        result=lambda out: {"result_count": len(out)},
    )
    async def search(
        self, user_id: str, query: str, *, limit: int = 5, policies: Mapping[str, Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        """Top matches among the user's devices in ``policies`` (device_id -> current path policy).

        A device missing from ``policies`` is not searched (not allowed / remote use off / indexing off)."""
        await self.ready()
        if not query.strip() or not policies:
            return []
        where = {"$and": [{"user_id": user_id}, {"device_id": {"$in": list(policies)}}]}
        raw = await self.store.search(query, limit=min(max(limit, 1), 20) * 4, where=where)
        out: list[dict[str, Any]] = []
        for r in raw:
            m = r.get("metadata") or {}
            source = m.get("device_id")
            pol = policies.get(source) if source is not None else None
            if pol is None or (
                m.get("device_id") != SERVER_DEVICE_ID and not allowed_by_policy(str(m.get("path", "")), pol)
            ):
                continue  # stale chunk of a folder that is no longer allowed
            out.append(
                {
                    "text": r["text"],
                    "path": m.get("path"),
                    "device_id": m.get("device_id"),
                    "page": None if m.get("page", -1) in (-1, None) else m["page"],
                    "score": r.get("distance"),
                }
            )
            if len(out) >= limit:
                break
        return out


def policy_from_effective(effective: Mapping[str, Any]) -> dict[str, Any] | None:
    """The path policy for search, or None when the user has not turned document indexing on."""
    if not effective.get("indexDocuments"):
        return None
    return path_policy(effective)
