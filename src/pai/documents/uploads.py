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
import hashlib
import json
import re
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pai.documents.index import (MAX_CHUNKS_PER_FILE, MAX_CHUNKS_PER_USER, SERVER_DEVICE_ID, Chunk, DocumentIndex)

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES_PER_USER = 200
MAX_PARALLEL_JOBS = 2
BATCH = 32                                           # chunks embedded per step (a Stop/Cancel lands between steps)
TEXT_EXTENSIONS = {"txt", "md", "csv", "log", "json", "rst"}
SUPPORTED = TEXT_EXTENSIONS | {"docx", "pdf"}
ACTIVE = {"queued", "indexing"}
_ID = re.compile(r"^doc_[0-9a-f]{16}$")


class UploadError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


class _Halt(Exception):
    def __init__(self, mode: str) -> None:
        self.mode = mode                             # "stop" | "cancel"


def clean_filename(name: str) -> str:
    base = (name or "").replace("\\", "/").split("/")[-1].strip()
    base = "".join(ch for ch in base if ch >= " " and ch != "\x7f" and ch not in '<>:"|?*')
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
    return (xml.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")
            .replace("&amp;", "&"))


def extract_pages(path: Path, ext: str) -> List[Tuple[Optional[int], str]]:
    """[(page or None, text)] of a file. Raises UploadError with a plain reason."""
    try:
        if ext in TEXT_EXTENSIONS:
            return [(None, path.read_bytes()[: 8 * 1024 * 1024].decode("utf-8", "replace"))]
        if ext == "docx":
            return [(None, _docx_text(path))]
        if ext == "pdf":
            try:
                from pypdf import PdfReader                     # optional dependency
            except ImportError:
                raise UploadError("PDF files need the 'pypdf' package on the server (uv add pypdf)") from None
            reader = PdfReader(str(path))
            if reader.is_encrypted:
                raise UploadError("this PDF is password protected")
            return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    except UploadError:
        raise
    except Exception as exc:
        raise UploadError(f"could not read this file ({type(exc).__name__})") from None
    raise UploadError(f"'.{ext}' files are not supported")


def chunk_text(text: str, max_chars: int = 1800, overlap: int = 200) -> List[str]:
    """Paragraph-first chunks of at most ``max_chars`` with a little overlap (the device chunker's twin)."""
    text = re.sub(r"[ \t]+", " ", text.replace("\r\n", "\n")).strip()
    if not text:
        return []
    out: List[str] = []
    cur = ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        while len(para) > max_chars:                    # one huge paragraph: cut it on a space when possible
            cut = para.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:cut].strip())
            para = para[max(cut - overlap, 1):] if len(para) - cut > overlap else para[cut:]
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
    def __init__(self, directory: Path, index: DocumentIndex, *, clock=time.time,
                 max_file_bytes: int = MAX_FILE_BYTES) -> None:
        self._dir = Path(directory)
        self._index = index
        self._clock = clock
        self._max = max_file_bytes
        self._recs: Dict[str, Dict[str, Any]] = {}
        self._tasks: Dict[str, "asyncio.Task[None]"] = {}
        self._halt: Dict[str, str] = {}
        self._sem = asyncio.Semaphore(MAX_PARALLEL_JOBS)
        self._loaded = False

    # ---- storage helpers
    def _user_dir(self, user_id: str) -> Path:
        safe = hashlib.sha1(user_id.encode()).hexdigest()[:24]      # a user id is never a path
        return self._dir / safe

    def _blob(self, rec: Dict[str, Any]) -> Path:
        return self._user_dir(rec["user_id"]) / f"{rec['id']}.bin"

    def _save(self, rec: Dict[str, Any]) -> None:
        rec["updated_at"] = self._clock()
        p = self._user_dir(rec["user_id"]) / f"{rec['id']}.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec), encoding="utf-8")
        tmp.replace(p)

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        for f in self._dir.glob("*/doc_*.json"):
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                if not _ID.match(str(rec.get("id"))):
                    continue
            except Exception:
                continue
            if rec.get("status") in ACTIVE:                             # the server stopped mid-job
                rec.update(status="stopped", error="Indexing was interrupted by a server restart. Start it again.")
                self._recs[rec["id"]] = rec
                self._save(rec)
            else:
                self._recs[rec["id"]] = rec

    def _own(self, user_id: str, doc_id: str) -> Dict[str, Any]:
        self._load()
        rec = self._recs.get(doc_id) if _ID.match(doc_id or "") else None
        if rec is None or rec["user_id"] != user_id:
            raise UploadError("file not found", 404)
        return rec

    @staticmethod
    def _virtual_path(rec: Dict[str, Any]) -> str:
        return f"/uploads/{rec['id']}/{rec['filename']}"

    @staticmethod
    def view(rec: Dict[str, Any]) -> Dict[str, Any]:
        total, done = rec.get("chunks_total") or 0, rec.get("chunks_done") or 0
        return {"id": rec["id"], "filename": rec["filename"], "size": rec["size"], "status": rec["status"],
                "error": rec.get("error"), "chunks": done if rec["status"] != "uploaded" else 0,
                "chunks_total": total, "percent": round(100 * done / total, 1) if total and rec["status"] in ACTIVE else None,
                "uploaded_at": rec["uploaded_at"], "indexed_at": rec.get("indexed_at"),
                "indexed": rec["status"] == "indexed"}

    # ---- API
    def list(self, user_id: str) -> List[Dict[str, Any]]:
        self._load()
        mine = [r for r in self._recs.values() if r["user_id"] == user_id]
        return [self.view(r) for r in sorted(mine, key=lambda r: r["uploaded_at"], reverse=True)]

    def get(self, user_id: str, doc_id: str) -> Dict[str, Any]:
        return self.view(self._own(user_id, doc_id))

    async def upload(self, user_id: str, filename: str, data: bytes) -> Dict[str, Any]:
        self._load()
        name = clean_filename(filename)
        ext = extension_of(name)
        if ext not in SUPPORTED:
            raise UploadError(f"'.{ext or '?'}' files are not supported. Use: {', '.join(sorted(SUPPORTED))}", 415)
        if not data:
            raise UploadError("the file is empty")
        if len(data) > self._max:
            raise UploadError(f"the file is larger than the {self._max // (1024 * 1024)} MB limit", 413)
        if ext == "pdf" and not data.startswith(b"%PDF"):
            raise UploadError("this does not look like a PDF file", 415)
        if ext == "docx" and not data.startswith(b"PK"):
            raise UploadError("this does not look like a Word (.docx) file", 415)
        if sum(1 for r in self._recs.values() if r["user_id"] == user_id) >= MAX_FILES_PER_USER:
            raise UploadError(f"you can keep at most {MAX_FILES_PER_USER} uploaded files; delete some first", 409)
        now = self._clock()
        rec = {"id": f"doc_{uuid.uuid4().hex[:16]}", "user_id": user_id, "filename": name, "ext": ext,
               "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "status": "uploaded", "error": None,
               "chunks_total": 0, "chunks_done": 0, "uploaded_at": now, "indexed_at": None, "updated_at": now}
        d = self._user_dir(user_id)
        d.mkdir(parents=True, exist_ok=True)
        self._blob(rec).write_bytes(data)
        self._blob(rec).chmod(0o600)
        self._recs[rec["id"]] = rec
        self._save(rec)
        return self.view(rec)

    async def read_text(self, user_id: str, doc_id: str, max_chars: int) -> Tuple[str, str, bool]:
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

    async def start(self, user_id: str, doc_id: str) -> Dict[str, Any]:
        rec = self._own(user_id, doc_id)
        if rec["status"] in ACTIVE:
            return self.view(rec)
        rec.update(status="queued", error=None, chunks_total=0, chunks_done=0)
        self._halt.pop(doc_id, None)
        self._save(rec)
        self._tasks[doc_id] = asyncio.create_task(self._run(rec), name=f"index-{doc_id}")
        return self.view(rec)

    async def _halt_job(self, rec: Dict[str, Any], mode: str) -> None:
        task = self._tasks.get(rec["id"])
        if task is None or task.done():
            return
        self._halt[rec["id"]] = mode
        await asyncio.gather(task, return_exceptions=True)

    async def stop(self, user_id: str, doc_id: str) -> Dict[str, Any]:
        """Stop indexing and keep what is already indexed (the file stays searchable in part)."""
        rec = self._own(user_id, doc_id)
        if rec["status"] not in ACTIVE:
            raise UploadError(f"nothing to stop: the file is {rec['status']}", 409)
        await self._halt_job(rec, "stop")
        return self.view(rec)

    async def cancel(self, user_id: str, doc_id: str) -> Dict[str, Any]:
        """Cancel indexing and remove whatever was indexed so far (the uploaded file stays)."""
        rec = self._own(user_id, doc_id)
        if rec["status"] not in ACTIVE:
            raise UploadError(f"nothing to cancel: the file is {rec['status']}", 409)
        await self._halt_job(rec, "cancel")
        return self.view(rec)

    async def unindex(self, user_id: str, doc_id: str) -> Dict[str, Any]:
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
        for p in (self._blob(rec), self._user_dir(user_id) / f"{doc_id}.json"):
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

    async def _run(self, rec: Dict[str, Any]) -> None:
        doc_id, user_id, vpath = rec["id"], rec["user_id"], self._virtual_path(rec)
        try:
            async with self._sem:
                self._check(doc_id)
                rec["status"] = "indexing"
                self._save(rec)
                pages = await asyncio.to_thread(extract_pages, self._blob(rec), rec["ext"])
                self._check(doc_id)
                chunks: List[Chunk] = []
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
                await self._index.remove(user_id, SERVER_DEVICE_ID, paths=[vpath])      # a re-index starts clean
                for i in range(0, len(chunks), BATCH):
                    self._check(doc_id)
                    await self._index.append_chunks(user_id, SERVER_DEVICE_ID, vpath, i, chunks[i:i + BATCH],
                                                    mtime=rec["uploaded_at"], size=rec["size"])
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
        except Exception as exc:                                            # never leave a job "indexing" forever
            rec.update(status="failed", error=f"indexing failed ({type(exc).__name__})", chunks_done=0)
        finally:
            self._halt.pop(doc_id, None)
            self._tasks.pop(doc_id, None)
            if doc_id in self._recs:
                self._save(rec)
