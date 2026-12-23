"""Files uploaded to the backend: list, upload, index / stop / cancel, remove from index, delete, isolation."""

from __future__ import annotations

import asyncio
import io
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pai.api.routes import documents as routes
from pai.documents.index import SERVER_DEVICE_ID, DocumentIndex
from pai.documents.service import DocumentService
from pai.documents.uploads import DocumentUploads, UploadError, chunk_text
from tests.plugins.test_document_index import FakeStore


def _docx(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:document><w:p><w:r><w:t>" + text + "</w:t></w:r></w:p></w:document>")
    return buf.getvalue()


@pytest.fixture
def env(tmp_path):
    idx = DocumentIndex(FakeStore())
    return DocumentUploads(tmp_path / "docs", idx), idx


async def _wait(up, user, doc, *states, tries=200):
    for _ in range(tries):
        if up.get(user, doc)["status"] in states:
            return up.get(user, doc)
        await asyncio.sleep(0.01)
    raise AssertionError(f"still {up.get(user, doc)['status']}")


def test_chunker_bounds_and_overlap():
    text = "\n\n".join(f"Paragraph {i} " + "word " * 120 for i in range(12))
    chunks = chunk_text(text)
    assert len(chunks) > 1 and all(0 < len(c) <= 1800 for c in chunks)
    assert chunk_text("   \n ") == []
    huge = chunk_text("x" * 7000)
    assert all(len(c) <= 1800 for c in huge) and len(huge) >= 4


async def test_upload_validates(env):
    up, _ = env
    for name, data, status in [
        ("a.exe", b"x", 415),
        ("a.e\u200bxe", b"x", 415),  # zero-width space inside the extension (ISS-0186)
        ("a.\u202etxt.exe", b"x", 415),  # right-to-left override
        ("a.\uff45\uff58\uff45", b"x", 415),  # fullwidth letters fold to "exe"
        ("a.hta", b"x", 415),
        ("a.reg", b"x", 415),
        ("a.deb", b"x", 415),
        ("a.txt", b"", 400),
        ("a.pdf", b"not a pdf", 415),
        ("a.docx", b"not zip", 415),
    ]:
        with pytest.raises(UploadError) as e:
            await up.upload("u", name, data)
        assert e.value.status == status
    small = DocumentUploads(up._dir, up._index, max_file_bytes=10)
    with pytest.raises(UploadError) as e:
        await small.upload("u", "a.txt", b"x" * 11)
    assert e.value.status == 413
    v = await up.upload("u", "../../etc/notes.txt", b"hello")  # a path in the name is just a name
    assert v["filename"] == "notes.txt" and v["status"] == "uploaded" and v["indexed"] is False


async def test_index_then_search_then_unindex_then_delete(env):
    up, idx = env
    v = await up.upload("u", "plan.docx", _docx("The flood cover excludes basements. " * 3))
    await up.start("u", v["id"])
    done = await _wait(up, "u", v["id"], "indexed", "failed")
    assert done["status"] == "indexed" and done["chunks"] >= 1 and done["indexed_at"]
    hits = await idx.search("u", "flood", policies={SERVER_DEVICE_ID: {}})
    assert hits and hits[0]["path"].endswith("plan.docx")
    assert await idx.search("other", "flood", policies={SERVER_DEVICE_ID: {}}) == []  # per user

    back = await up.unindex("u", v["id"])
    assert back["status"] == "uploaded" and await idx.count("u") == 0
    assert (up._blob(up._recs[v["id"]])).exists()  # the file stays

    await up.start("u", v["id"])
    await _wait(up, "u", v["id"], "indexed")
    await up.delete("u", v["id"])
    assert await idx.count("u") == 0 and up.list("u") == []
    with pytest.raises(UploadError):
        up.get("u", v["id"])


async def test_stop_keeps_partial_cancel_removes_it(env, monkeypatch):
    up, idx = env
    big = ("\n\n".join(f"sentence number {i} " + "filler " * 60 for i in range(400))).encode()
    real = idx.append_chunks

    async def slow(*a, **k):
        r = await real(*a, **k)
        await asyncio.sleep(0.02)
        return r

    monkeypatch.setattr(idx, "append_chunks", slow)

    v = await up.upload("u", "big.txt", big)
    await up.start("u", v["id"])
    await _wait(up, "u", v["id"], "indexing")
    await asyncio.sleep(0.05)
    stopped = await up.stop("u", v["id"])
    assert stopped["status"] == "stopped"
    kept = await idx.count("u")
    assert 0 < kept < up._recs[v["id"]]["chunks_total"]  # partial stays

    await up.start("u", v["id"])
    await _wait(up, "u", v["id"], "indexing")
    await asyncio.sleep(0.05)
    cancelled = await up.cancel("u", v["id"])
    assert cancelled["status"] == "uploaded" and await idx.count("u") == 0  # partial removed
    with pytest.raises(UploadError) as e:
        await up.cancel("u", v["id"])
    assert e.value.status == 409


async def test_failures_are_plain_and_leave_nothing(env):
    up, idx = env
    empty = await up.upload("u", "blank.txt", b"   \n  ")
    await up.start("u", empty["id"])
    r = await _wait(up, "u", empty["id"], "failed")
    assert "no readable text" in r["error"] and await idx.count("u") == 0


async def test_other_users_files_are_not_found_and_restart_marks_interrupted(env, tmp_path):
    up, idx = env
    v = await up.upload("alice", "a.txt", b"alpha beta")
    with pytest.raises(UploadError) as e:
        await up.start("bob", v["id"])
    assert e.value.status == 404
    with pytest.raises(UploadError):
        up.get("bob", "../../x")
    up._recs[v["id"]]["status"] = "indexing"
    up._save(up._recs[v["id"]])
    fresh = DocumentUploads(up._dir, idx)  # a restart
    assert fresh.get("alice", v["id"])["status"] == "stopped" and "restart" in fresh.get("alice", v["id"])["error"]


def make_app(up):
    app = FastAPI()

    @app.middleware("http")
    async def auth(request: Request, call_next):
        request.state.user_id = request.headers.get("X-User")
        return await call_next(request)

    app.include_router(routes.router, prefix="/api/v1")
    app.state.context = SimpleNamespace(orchestrator=SimpleNamespace(documents=SimpleNamespace(uploads=up)))
    return app


def test_http_surface(tmp_path):
    up = DocumentUploads(tmp_path / "d", DocumentIndex(FakeStore()))
    with TestClient(make_app(up)) as c:
        h = {"X-User": "u1"}
        r = c.post("/api/v1/documents/uploads?filename=n.txt", content=b"flood cover notes", headers=h)
        assert r.status_code == 200, r.text
        doc = r.json()["id"]
        assert c.post("/api/v1/documents/uploads?filename=n.exe", content=b"x", headers=h).status_code == 415
        assert [f["id"] for f in c.get("/api/v1/documents/uploads", headers=h).json()["files"]] == [doc]
        assert c.get("/api/v1/documents/uploads", headers={"X-User": "u2"}).json()["files"] == []
        assert c.post(f"/api/v1/documents/uploads/{doc}/index", headers={"X-User": "u2"}).status_code == 404
        assert c.post(f"/api/v1/documents/uploads/{doc}/stop", headers=h).status_code == 409
        assert c.post(f"/api/v1/documents/uploads/{doc}/index", headers=h).status_code == 200
        import time

        for _ in range(100):
            if c.get(f"/api/v1/documents/uploads/{doc}", headers=h).json()["status"] == "indexed":
                break
            time.sleep(0.02)
        assert c.get(f"/api/v1/documents/uploads/{doc}", headers=h).json()["status"] == "indexed"
        assert c.post(f"/api/v1/documents/uploads/{doc}/unindex", headers=h).json()["status"] == "uploaded"
        assert c.delete(f"/api/v1/documents/uploads/{doc}", headers=h).status_code == 204
        assert c.get(f"/api/v1/documents/uploads/{doc}", headers=h).status_code == 404


async def test_search_includes_server_uploads(env):
    up, idx = env
    svc = DocumentService(
        idx,
        plugin_manager=SimpleNamespace(),
        device_manager=SimpleNamespace(list_devices=lambda u: _none()),
        uploads=up,
    )
    v = await up.upload("u", "n.txt", b"the warranty covers flood damage")
    await up.start("u", v["id"])
    await _wait(up, "u", v["id"], "indexed")
    hits = await svc.search("u", "warranty", source_device_id=None)
    assert hits and hits[0]["device_id"] == SERVER_DEVICE_ID


async def _none():
    return []


async def test_a_folder_with_the_old_digest_name_is_renamed_on_load(tmp_path):
    """User folders were named with a sha1 of the user id; they are now sha256. Existing uploads must stay readable."""
    root = tmp_path / "docs"
    first = DocumentUploads(root, DocumentIndex(FakeStore()))
    doc = (await first.upload("u", "a.txt", b"hello old folder"))["id"]
    (current,) = [p for p in root.iterdir() if p.is_dir()]
    old = root / "0123456789abcdef01234567"  # any 24-hex name: the old digest
    current.rename(old)
    other = root / "keepme"  # not digest-named: never touched
    other.mkdir()

    second = DocumentUploads(root, DocumentIndex(FakeStore()))
    assert second.get("u", doc)["filename"] == "a.txt"
    assert current.is_dir() and (current / f"{doc}.bin").exists()
    assert not old.exists() and other.is_dir()

    third = DocumentUploads(root, DocumentIndex(FakeStore()))  # repeating is harmless
    assert third.get("u", doc)["filename"] == "a.txt"


def test_chunk_ids_are_sha256_and_depend_on_every_part():
    from pai.documents.index import chunk_id

    a = chunk_id("u", "d", "/p", 0)
    assert len(a) == 64 and a == chunk_id("u", "d", "/p", 0)
    assert (
        len(
            {
                a,
                chunk_id("v", "d", "/p", 0),
                chunk_id("u", "e", "/p", 0),
                chunk_id("u", "d", "/q", 0),
                chunk_id("u", "d", "/p", 1),
            }
        )
        == 5
    )


def test_chunked_body_over_the_cap_is_refused_while_reading(tmp_path):
    """ISS-0182: no Content-Length to check, so the cap applies to the bytes read; the file is never stored.
    Since ISS-0444 the service enforces the cap while writing to disk, so it is set on the service."""
    up = DocumentUploads(tmp_path / "d", DocumentIndex(FakeStore()), max_file_bytes=1000)
    read = []

    def body():
        for _ in range(50):
            read.append(1)
            yield b"x" * 100

    with TestClient(make_app(up)) as c:
        r = c.post("/api/v1/documents/uploads?filename=big.txt", content=body(), headers={"X-User": "u1"})
        assert r.status_code == 413
        assert up.list("u1") == []
        ok = c.post("/api/v1/documents/uploads?filename=ok.txt", content=iter([b"a" * 400, b"b" * 400]), headers={"X-User": "u1"})
        assert ok.status_code == 200
