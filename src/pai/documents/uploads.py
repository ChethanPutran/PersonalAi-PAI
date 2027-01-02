"""Files the user uploads to the backend itself (not from a device) and indexes for document search.

Lifecycle of an upload:  uploaded -> queued -> indexing -> indexed
                                         \\-> stopped   (Stop: keeps what was indexed so far)
                                         \\-> uploaded  (Cancel: removes the partial index)
                                         \\-> failed    (readable reason in ``error``)
Uploading never indexes by itself: the user (or the app's "index after upload" choice) starts it, can stop or
cancel it, can take a file out of the index but keep it, or delete it (file and index).

Storage: ``<directory>/<user>/<doc_id>.bin`` + ``<doc_id>.json`` (the record). The text is extracted on the
backend (a thread, never the event loop), chunked, and added to the same index device files use, under the
pseudo device ``server``. Extracted text is untrusted data like any other chunk.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import hashlib
import json
import re
import shutil
import time
import unicodedata
import uuid
import zipfile
from collections.abc import AsyncIterable, AsyncIterator, Callable
from pathlib import Path
from typing import Any

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from pai.documents.formats import BLOCKED_EXTENSIONS
from pai.documents.index import MAX_CHUNKS_PER_FILE, MAX_CHUNKS_PER_USER, SERVER_DEVICE_ID, Chunk, DocumentIndex

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES_PER_USER = 200
# All of one user's uploads together, and how many uploads of one user may be written at the same time (ISS-0444).
# The app sets both from ``uploads:`` in config.yaml; these are the defaults for a service built without config.
MAX_BYTES_PER_USER = 1024 * 1024 * 1024
MAX_CONCURRENT_UPLOADS_PER_USER = 2
ORIGIN = "origin"  # field of a record: a ``DocumentOrigin``
_MAGIC_BYTES = 4  # the longest file signature checked before a file is kept (``%PDF``)
MAX_PARALLEL_JOBS = 2
BATCH = 32  # chunks embedded per step (a Stop/Cancel lands between steps)
TEXT_EXTENSIONS = {
    "txt",
    "md",
    "markdown",
    "csv",
    "tsv",
    "log",
    "json",
    "rst",
    "yaml",
    "yml",
    "toml",
    "ini",
    "cfg",
    "xml",
    "html",
    "htm",
    "tex",
}
# Any file type can be stored (a document can be anything); programs and macro files cannot. Only these are READ for search:
INDEXABLE = TEXT_EXTENSIONS | {"docx", "pdf", "xlsx"}
ACTIVE = {"queued", "indexing"}
_DIGEST_DIR = re.compile(r"[0-9a-f]{24}")  # how a user's folder is named (see UploadStore._user_dir)
_ID = re.compile(r"^doc_[0-9a-f]{16}$")


class DocumentOrigin(BaseModel):
    """That PAI made a document, and in which chat. A file the user uploaded has none."""

    model_config = ConfigDict(frozen=True)

    session_id: str | None = Field(default=None, description="The chat; gone when the chat was deleted")


def origin_of(task: Any) -> DocumentOrigin:
    """What is noted on a document that ``task`` makes."""
    return DocumentOrigin(session_id=getattr(task, "session_id", None))


class UploadError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class _Halt(Exception):
    def __init__(self, mode: str) -> None:
        self.mode = mode  # "stop" | "cancel"


def clean_filename(name: str) -> str:
    base = unicodedata.normalize("NFKC", name or "").replace("\\", "/").split("/")[-1].strip()
    # Control and format characters (zero-width space, right-to-left override, ...) hide or flip an extension: drop them
    # so the extension that is checked is the one the user would see (ISS-0186).
    base = "".join(
        ch
        for ch in base
        if ch >= " " and ch != "\x7f" and ch not in '<>:"|?*' and unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co")
    )
    base = base.strip(". ")[:200]
    return base or "file"


def extension_of(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name.strip(".") else ""


# ------------------------------------------------------------------ text extraction (blocking: run in a thread)


def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > 64 * 1024 * 1024:
            raise UploadError("this Word file is too large to read")
        xml = z.read(info).decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    xml = re.sub(r"<[^>]+>", "", xml)
    return (
        xml.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&apos;", "'")
        .replace("&amp;", "&")
    )


def extract_pages(path: Path, ext: str) -> list[tuple[int | None, str]]:
    """[(page or None, text)] of a file. Raises UploadError with a plain reason."""
    try:
        if ext in TEXT_EXTENSIONS:
            return [(None, path.read_bytes()[: 8 * 1024 * 1024].decode("utf-8", "replace"))]
        if ext == "docx":
            return [(None, _docx_text(path))]
        if ext == "xlsx":
            from pai.documents.tables import TableError, read_workbook, sheet_as_text

            try:
                sheets, _ = read_workbook(path, "xlsx")
            except TableError as exc:
                raise UploadError(str(exc)) from None
            return [(None, sheet_as_text(sheets, max_rows=2000))]
        if ext == "pdf":
            try:
                from pypdf import PdfReader  # optional dependency
            except ImportError:
                raise UploadError("PDF files need the 'pypdf' package on the server (uv add pypdf)") from None
            reader = PdfReader(str(path))
            if reader.is_encrypted:
                raise UploadError("this PDF is password protected")
            return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    except UploadError:
        raise
    except Exception as exc:  # noqa: BLE001 - third-party parser, reported as UploadError
        raise UploadError(f"could not read this file ({type(exc).__name__})") from None
    try:  # any other type: the format registry, which accepts text only
        from pai.documents.formats import format_for

        fmt = format_for(ext)
        if fmt.kind == "text":
            return [(None, fmt.text(path, ext, max_chars=8 * 1024 * 1024))]
    except UploadError:
        raise
    except Exception as exc:  # noqa: BLE001 - format reader, reported as UploadError
        raise UploadError(
            str(exc) if exc.__class__.__name__ == "TableError" else f"could not read this file ({type(exc).__name__})"
        ) from None
    raise UploadError(f"'.{ext}' files have no text to index")


def chunk_text(text: str, max_chars: int = 1800, overlap: int = 200) -> list[str]:
    """Paragraph-first chunks of at most ``max_chars`` with a little overlap (the device chunker's twin)."""
    text = re.sub(r"[ \t]+", " ", text.replace("\r\n", "\n")).strip()
    if not text:
        return []
    out: list[str] = []
    cur = ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        while len(para) > max_chars:  # one huge paragraph: cut it on a space when possible
            cut = para.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:cut].strip())
            para = para[max(cut - overlap, 1) :] if len(para) - cut > overlap else para[cut:]
        if cur and len(cur) + len(para) + 2 > max_chars:
            out.append(cur)
            cur = cur[-overlap:] + "\n\n" + para if overlap else para
            if len(cur) > max_chars:
                cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur.strip():
        out.append(cur)
    return [c for c in out if c.strip()]


# ------------------------------------------------------------------ the service


class DocumentUploads:
    def __init__(
        self,
        directory: Path,
        index: DocumentIndex,
        *,
        clock: Callable[[], float] = time.time,
        max_file_bytes: int = MAX_FILE_BYTES,
        max_bytes_per_user: int = MAX_BYTES_PER_USER,
        max_concurrent_per_user: int = MAX_CONCURRENT_UPLOADS_PER_USER,
    ) -> None:
        self._dir = Path(directory)
        self._index = index
        self._clock = clock
        self._max = max_file_bytes
        self._quota = max_bytes_per_user
        self._max_concurrent = max_concurrent_per_user
        self._writing: dict[str, int] = {}  # user -> uploads being written now
        self._reserved: dict[str, int] = {}  # user -> bytes written so far by those uploads (counted in the quota)
        self._recs: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._halt: dict[str, str] = {}
        self._sem = asyncio.Semaphore(MAX_PARALLEL_JOBS)
        self._locks: dict[str, asyncio.Lock] = {}  # one edit at a time per file (read-modify-write)
        self._loaded = False

    # ---- storage helpers
    def _user_dir(self, user_id: str) -> Path:
        safe = hashlib.sha256(user_id.encode()).hexdigest()[:24]  # a user id is never a path
        return self._dir / safe

    def _migrate_user_dirs(self) -> None:
        """Rename a user's folder from its old name (a 24-hex digest of the user id, sha1 until 2026-12-14) to the sha256 one.

        Only a folder named like a digest whose own records belong to a user whose current folder name differs is
        touched, so nothing else in the uploads folder is moved. An existing target gets the missing files merged in.
        Safe to repeat: after the first run every folder already has its current name.
        """
        if not self._dir.is_dir():
            return
        for folder in [p for p in self._dir.iterdir() if p.is_dir()]:
            first = next(folder.glob("doc_*.json"), None)
            if first is None:
                continue
            try:
                user_id = str(json.loads(first.read_text(encoding="utf-8"))["user_id"])
            except (OSError, ValueError, KeyError) as exc:
                logger.debug("cannot read {} to migrate its folder: {}", first, type(exc).__name__)
                continue
            target = self._user_dir(user_id)
            if folder == target or not _DIGEST_DIR.fullmatch(folder.name):
                continue
            if not target.exists():
                folder.rename(target)
                continue
            for child in folder.iterdir():
                if not (target / child.name).exists():
                    child.rename(target / child.name)
            with contextlib.suppress(OSError):  # leftovers (name clashes) stay where they are, nothing is deleted
                folder.rmdir()

    def _blob(self, rec: dict[str, Any]) -> Path:
        return self._user_dir(rec["user_id"]) / f"{rec['id']}.bin"

    def _save(self, rec: dict[str, Any]) -> None:
        rec["updated_at"] = self._clock()
        p = self._user_dir(rec["user_id"]) / f"{rec['id']}.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec), encoding="utf-8")
        tmp.replace(p)

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        self._migrate_user_dirs()
        for f in self._dir.glob("*/doc_*.json"):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                if not _ID.match(str(rec.get("id"))):
                    continue
            except Exception as exc:  # noqa: BLE001 - one bad record must not stop loading
                logger.debug("skipping unreadable upload record {}: {}", f, type(exc).__name__)
                continue
            if rec.get("status") in ACTIVE:  # the server stopped mid-job
                rec.update(status="stopped", error="Indexing was interrupted by a server restart. Start it again.")
                self._recs[rec["id"]] = rec
                self._save(rec)
            else:
                self._recs[rec["id"]] = rec

    def _own(self, user_id: str, doc_id: str) -> dict[str, Any]:
        self._load()
        rec = self._recs.get(doc_id) if _ID.match(doc_id or "") else None
        if rec is None or rec["user_id"] != user_id:
            raise UploadError("file not found", 404)
        return rec

    @staticmethod
    def _virtual_path(rec: dict[str, Any]) -> str:
        return f"/uploads/{rec['id']}/{rec['filename']}"

    @staticmethod
    def view(rec: dict[str, Any]) -> dict[str, Any]:
        total, done = rec.get("chunks_total") or 0, rec.get("chunks_done") or 0
        return {
            "id": rec["id"],
            "filename": rec["filename"],
            "size": rec["size"],
            "status": rec["status"],
            "error": rec.get("error"),
            "chunks": done if rec["status"] != "uploaded" else 0,
            "chunks_total": total,
            "percent": round(100 * done / total, 1) if total and rec["status"] in ACTIVE else None,
            "uploaded_at": rec["uploaded_at"],
            "indexed_at": rec.get("indexed_at"),
            "indexed": rec["status"] == "indexed",
            "made_by_pai": rec.get(ORIGIN) is not None,
            "session_id": (rec.get(ORIGIN) or {}).get("session_id"),
        }

    # ---- API
    def list(self, user_id: str) -> builtins.list[dict[str, Any]]:
        self._load()
        mine = [r for r in self._recs.values() if r["user_id"] == user_id]
        return [self.view(r) for r in sorted(mine, key=lambda r: r["uploaded_at"], reverse=True)]

    def get(self, user_id: str, doc_id: str) -> dict[str, Any]:
        return self.view(self._own(user_id, doc_id))

    def used_bytes(self, user_id: str) -> int:
        """Bytes the user's kept uploads take, plus what their uploads in progress have written so far."""
        self._load()
        kept = sum(int(r.get("size") or 0) for r in self._recs.values() if r["user_id"] == user_id)
        return kept + self._reserved.get(user_id, 0)

    def _quota_error(self) -> UploadError:
        mb = self._quota // (1024 * 1024)
        return UploadError(f"your uploads would take more than your {mb} MB of space; delete some files first", 409)

    def _too_large(self) -> UploadError:
        return UploadError(f"the file is larger than the {self._max // (1024 * 1024)} MB limit", 413)

    @staticmethod
    def _check_name(filename: str) -> tuple[str, str]:
        name = clean_filename(filename)
        ext = extension_of(name)
        if not ext:
            raise UploadError("give the file a name with an extension, for example notes.txt", 415)
        if ext in BLOCKED_EXTENSIONS:
            raise UploadError(f"'.{ext}' files are programs or scripts and are not accepted", 415)
        return name, ext

    @staticmethod
    def _check_signature(ext: str, head: bytes) -> None:
        if ext == "pdf" and not head.startswith(b"%PDF"):
            raise UploadError("this does not look like a PDF file", 415)
        if ext == "docx" and not head.startswith(b"PK"):
            raise UploadError("this does not look like a Word (.docx) file", 415)
        if ext == "xlsx" and not head.startswith(b"PK"):
            raise UploadError("this does not look like an Excel (.xlsx) file", 415)

    async def upload(
        self, user_id: str, filename: str, data: bytes, *, origin: DocumentOrigin | None = None
    ) -> dict[str, Any]:
        """Keep ``data`` (already in memory: a generated or converted file) as one of the user's uploads."""
        if len(data) > self._max:  # refused before anything is written, like a too-large Content-Length
            raise self._too_large()

        async def one_piece() -> AsyncIterator[bytes]:
            yield data

        return await self.upload_stream(user_id, filename, one_piece(), declared_size=len(data), origin=origin)

    async def upload_stream(
        self,
        user_id: str,
        filename: str,
        chunks: AsyncIterable[bytes],
        *,
        declared_size: int | None = None,
        origin: DocumentOrigin | None = None,
    ) -> dict[str, Any]:
        """Write an upload to disk piece by piece, never holding the whole file in memory (ISS-0444).

        The size cap and the user's space quota are checked before the first byte (from ``declared_size``) and again
        while writing, so a body without a Content-Length is cut off at the cap too. The file is written to a
        ``.part`` file next to its final place and renamed only when complete and valid; any refusal, error or
        dropped connection deletes the part file. At most ``max_concurrent_per_user`` uploads of one user are
        written at the same time (429 otherwise).
        """
        self._load()
        name, ext = self._check_name(filename)
        if declared_size is not None:
            if declared_size > self._max:
                raise self._too_large()
            if self.used_bytes(user_id) + declared_size > self._quota:
                raise self._quota_error()
        if sum(1 for r in self._recs.values() if r["user_id"] == user_id) >= MAX_FILES_PER_USER:
            raise UploadError(f"you can keep at most {MAX_FILES_PER_USER} uploaded files; delete some first", 409)
        if self._writing.get(user_id, 0) >= self._max_concurrent:
            raise UploadError(
                f"you can upload at most {self._max_concurrent} files at the same time; wait for one to finish", 429
            )
        doc_id = f"doc_{uuid.uuid4().hex[:16]}"
        d = self._user_dir(user_id)
        d.mkdir(parents=True, exist_ok=True)
        part = d / f"{doc_id}.part"
        self._writing[user_id] = self._writing.get(user_id, 0) + 1
        size = 0
        reserved = 0  # what this upload added to self._reserved (taken back in finally)
        digest = hashlib.sha256()
        head = b""
        try:
            with part.open("wb") as out:
                part.chmod(0o600)
                async for chunk in chunks:
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > self._max:
                        raise self._too_large()
                    self._reserved[user_id] = self._reserved.get(user_id, 0) + len(chunk)
                    reserved += len(chunk)
                    if self.used_bytes(user_id) > self._quota:
                        raise self._quota_error()
                    if len(head) < _MAGIC_BYTES:
                        head += chunk[: _MAGIC_BYTES - len(head)]
                        if len(head) >= _MAGIC_BYTES:
                            self._check_signature(ext, head)  # a wrong file type stops at its first bytes
                    digest.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
            if not size:
                raise UploadError("the file is empty")
            self._check_signature(ext, head)  # a file shorter than the longest signature
            now = self._clock()
            rec: dict[str, Any] = {
                "id": doc_id,
                "user_id": user_id,
                "filename": name,
                "ext": ext,
                "size": size,
                "sha256": digest.hexdigest(),
                "status": "uploaded",
                "error": None,
                "chunks_total": 0,
                "chunks_done": 0,
                "uploaded_at": now,
                "indexed_at": None,
                "updated_at": now,
                **({ORIGIN: origin.model_dump()} if origin is not None else {}),
            }
            part.replace(self._blob(rec))
            self._recs[rec["id"]] = rec
            self._save(rec)
            return self.view(rec)
        finally:
            part.unlink(missing_ok=True)  # gone already after the rename; removed after any refusal or error
            self._reserved[user_id] = self._reserved.get(user_id, 0) - reserved
            if self._reserved[user_id] <= 0:
                self._reserved.pop(user_id, None)
            self._writing[user_id] -= 1
            if self._writing[user_id] <= 0:
                self._writing.pop(user_id, None)

    def forget_session(self, user_id: str, session_id: str) -> int:
        """The chat was deleted: its documents are the user's and stay, without the chat they came from."""
        self._load()
        found = [
            rec
            for rec in self._recs.values()
            if rec["user_id"] == user_id and (rec.get(ORIGIN) or {}).get("session_id") == session_id
        ]
        for rec in found:
            rec[ORIGIN] = DocumentOrigin().model_dump()
            self._save(rec)
        return len(found)

    def free_name(self, user_id: str, filename: str) -> str:
        """``filename``, or the first of ``report (2).txt``, ``report (3).txt`` ... that is not taken."""
        name, number = clean_filename(filename), 2
        plain = Path(name)
        while self.exists(user_id, name):
            name, number = f"{plain.stem} ({number}){plain.suffix}", number + 1
        return name

    def exists(self, user_id: str, filename: str) -> bool:
        self._load()
        want = clean_filename(filename).lower()
        return any(r["user_id"] == user_id and r["filename"].lower() == want for r in self._recs.values())

    async def edit(self, user_id: str, doc_id: str, change: Callable[[Path], tuple[bytes, Any]]) -> Any:
        """Rewrite one of the user's files: ``change(path) -> (new bytes, result)`` runs in a thread under a per-file lock.
        The old version is kept as ``<id>.prev`` (one step back), the new one replaces it atomically, and a search index
        built from the old content is dropped (it would be stale) - the file stays and can be indexed again."""
        rec = self._own(user_id, doc_id)
        async with self._locks.setdefault(doc_id, asyncio.Lock()):
            if rec["status"] in ACTIVE:
                raise UploadError("this file is being indexed right now; try again in a moment", 409)
            path = self._blob(rec)
            if not path.exists():
                raise UploadError("file not found", 404)
            data, result = await asyncio.to_thread(change, path)
            if not data:
                raise UploadError("the change produced an empty file")
            if len(data) > self._max:
                raise UploadError(f"the file would be larger than the {self._max // (1024 * 1024)} MB limit", 413)
            if len(data) > int(rec.get("size") or 0) and (
                self.used_bytes(user_id) - int(rec.get("size") or 0) + len(data) > self._quota
            ):
                raise self._quota_error()  # an edit may not grow the user's uploads past their space (ISS-0444)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.chmod(0o600)
            shutil.copy2(path, path.with_suffix(".prev"))
            tmp.replace(path)
            if rec["status"] == "indexed" and self._index is not None:
                await self._index.remove(user_id, SERVER_DEVICE_ID, paths=[self._virtual_path(rec)])
                rec.update(status="uploaded", error=None, chunks_total=0, chunks_done=0, indexed_at=None)
            rec.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
            self._save(rec)
            return result

    def locate(self, user_id: str, doc_id: str | None = None, name: str | None = None) -> tuple[dict[str, Any], Path]:
        """(record, file path) of ONE of the user's uploads, by id or by file name (case-insensitive).
        Someone else's file reads as not found; a name that matches several files is an error that lists them."""
        self._load()
        if doc_id:
            rec = self._own(user_id, str(doc_id))
        elif name:
            want = clean_filename(str(name)).lower()
            hits = [r for r in self._recs.values() if r["user_id"] == user_id and r["filename"].lower() == want]
            if not hits:
                raise UploadError(f"You have no uploaded file called '{name}'.", 404)
            if len(hits) > 1:
                raise UploadError(
                    f"Several uploaded files are called '{name}'; use the id of one: "
                    + ", ".join(h["id"] for h in hits[:5]),
                    409,
                )
            rec = hits[0]
        else:
            raise UploadError("Say which file: give its id (doc_id) or its file name (name).")
        path = self._blob(rec)
        if not path.exists():
            raise UploadError("file not found", 404)
        return rec, path

    async def read_text(self, user_id: str, doc_id: str, max_chars: int) -> tuple[str, str, bool]:
        """(file name, text, truncated) of one of the user's uploads, for a chat attachment. Does not index it.
        The text is untrusted data. Extraction runs in a thread."""
        rec = self._own(user_id, doc_id)
        path = self._blob(rec)
        if not path.exists():
            raise UploadError("file not found", 404)
        pages = await asyncio.to_thread(extract_pages, path, rec["ext"])
        text = "\n\n".join(t.strip() for _, t in pages if t and t.strip())
        text = re.sub(r"[ \t]+", " ", text.replace("\r\n", "\n")).strip()
        if not text:
            raise UploadError(f"{rec['filename']} has no text to read")
        return rec["filename"], text[:max_chars], len(text) > max_chars

    async def start(self, user_id: str, doc_id: str) -> dict[str, Any]:
        rec = self._own(user_id, doc_id)
        if rec["status"] in ACTIVE:
            return self.view(rec)
        rec.update(status="queued", error=None, chunks_total=0, chunks_done=0)
        self._halt.pop(doc_id, None)
        self._save(rec)
        self._tasks[doc_id] = asyncio.create_task(self._run(rec), name=f"index-{doc_id}")
        return self.view(rec)

    async def _halt_job(self, rec: dict[str, Any], mode: str) -> None:
        task = self._tasks.get(rec["id"])
        if task is None or task.done():
            return
        self._halt[rec["id"]] = mode
        await asyncio.gather(task, return_exceptions=True)

    async def stop(self, user_id: str, doc_id: str) -> dict[str, Any]:
        """Stop indexing and keep what is already indexed (the file stays searchable in part)."""
        rec = self._own(user_id, doc_id)
        if rec["status"] not in ACTIVE:
            raise UploadError(f"nothing to stop: the file is {rec['status']}", 409)
        await self._halt_job(rec, "stop")
        return self.view(rec)

    async def cancel(self, user_id: str, doc_id: str) -> dict[str, Any]:
        """Cancel indexing and remove whatever was indexed so far (the uploaded file stays)."""
        rec = self._own(user_id, doc_id)
        if rec["status"] not in ACTIVE:
            raise UploadError(f"nothing to cancel: the file is {rec['status']}", 409)
        await self._halt_job(rec, "cancel")
        return self.view(rec)

    async def unindex(self, user_id: str, doc_id: str) -> dict[str, Any]:
        """Take the file out of the search index but keep the uploaded file."""
        rec = self._own(user_id, doc_id)
        await self._halt_job(rec, "cancel")
        await self._index.remove(user_id, SERVER_DEVICE_ID, paths=[self._virtual_path(rec)])
        rec.update(status="uploaded", error=None, chunks_total=0, chunks_done=0, indexed_at=None)
        self._save(rec)
        return self.view(rec)

    async def delete(self, user_id: str, doc_id: str) -> None:
        """Delete the file and everything indexed from it."""
        rec = self._own(user_id, doc_id)
        await self._halt_job(rec, "cancel")
        await self._index.remove(user_id, SERVER_DEVICE_ID, paths=[self._virtual_path(rec)])
        for p in (self._blob(rec), self._blob(rec).with_suffix(".prev"), self._user_dir(user_id) / f"{doc_id}.json"):
            p.unlink(missing_ok=True)
        self._recs.pop(doc_id, None)
        self._tasks.pop(doc_id, None)
        self._halt.pop(doc_id, None)

    async def shutdown(self) -> None:
        for t in list(self._tasks.values()):
            t.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    # ---- the indexing job
    def _check(self, doc_id: str) -> None:
        mode = self._halt.get(doc_id)
        if mode:
            raise _Halt(mode)

    async def _run(self, rec: dict[str, Any]) -> None:
        doc_id, user_id, vpath = rec["id"], rec["user_id"], self._virtual_path(rec)
        try:
            async with self._sem:
                self._check(doc_id)
                rec["status"] = "indexing"
                self._save(rec)
                pages = await asyncio.to_thread(extract_pages, self._blob(rec), rec["ext"])
                self._check(doc_id)
                chunks: list[Chunk] = []
                for page, text in pages:
                    chunks += [Chunk(c, page) for c in chunk_text(text)]
                    if len(chunks) >= MAX_CHUNKS_PER_FILE:
                        break
                chunks = chunks[:MAX_CHUNKS_PER_FILE]
                if not chunks:
                    raise UploadError("no readable text was found in this file (a scanned PDF needs OCR first)")
                if await self._index.count(user_id) + len(chunks) > MAX_CHUNKS_PER_USER:
                    raise UploadError("the document index is full; delete some files first")
                rec["chunks_total"], rec["chunks_done"] = len(chunks), 0
                await self._index.remove(user_id, SERVER_DEVICE_ID, paths=[vpath])  # a re-index starts clean
                for i in range(0, len(chunks), BATCH):
                    self._check(doc_id)
                    await self._index.append_chunks(
                        user_id,
                        SERVER_DEVICE_ID,
                        vpath,
                        i,
                        chunks[i : i + BATCH],
                        mtime=rec["uploaded_at"],
                        size=rec["size"],
                    )
                    rec["chunks_done"] = min(i + BATCH, len(chunks))
                self._check(doc_id)
                rec.update(status="indexed", error=None, indexed_at=self._clock())
        except _Halt as h:
            if h.mode == "cancel":
                await self._index.remove(user_id, SERVER_DEVICE_ID, paths=[vpath])
                rec.update(status="uploaded", error=None, chunks_total=0, chunks_done=0, indexed_at=None)
            else:
                rec.update(status="stopped", error=None)
        except UploadError as exc:
            await self._index.remove(user_id, SERVER_DEVICE_ID, paths=[vpath])
            rec.update(status="failed", error=str(exc), chunks_done=0)
        except asyncio.CancelledError:
            rec.update(status="stopped", error="Indexing was interrupted by a server shutdown.")
            raise
        except Exception as exc:  # noqa: BLE001 - never leave a job "indexing" forever
            rec.update(status="failed", error=f"indexing failed ({type(exc).__name__})", chunks_done=0)
        finally:
            self._halt.pop(doc_id, None)
            self._tasks.pop(doc_id, None)
            if doc_id in self._recs:
                self._save(rec)
