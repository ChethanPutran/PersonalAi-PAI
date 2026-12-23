"""ISS-0444: uploads are written to disk as they arrive, cut off at the cap, bounded per user in space and in
concurrent uploads, and every other request body is limited app-wide."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from pai.config.app import Config
from pai.documents.index import DocumentIndex
from pai.documents.uploads import DocumentUploads, UploadError
from pai.server.application import create_app
from tests.plugins.test_document_index import FakeStore


def _uploads(tmp_path: Path, **limits: int) -> DocumentUploads:
    return DocumentUploads(tmp_path / "docs", DocumentIndex(FakeStore()), **limits)


def _files(tmp_path: Path) -> list[str]:
    root = tmp_path / "docs"
    return sorted(p.name for p in root.rglob("*") if p.is_file()) if root.exists() else []


async def _pieces(count: int, size: int, read: list[int], first: bytes = b"") -> AsyncIterator[bytes]:
    for i in range(count):
        read.append(i)
        yield (first if i == 0 and first else b"x" * size)


async def test_a_stream_over_the_cap_stops_reading_and_leaves_no_file(tmp_path: Path) -> None:
    up = _uploads(tmp_path, max_file_bytes=1000)
    read: list[int] = []
    with pytest.raises(UploadError) as err:
        await up.upload_stream("u1", "big.txt", _pieces(50, 100, read))
    assert err.value.status == 413
    assert len(read) == 11  # stopped at the piece that went over, not after all 50
    assert _files(tmp_path) == [] and up.list("u1") == [] and up.used_bytes("u1") == 0


async def test_a_too_large_declared_size_is_refused_before_reading(tmp_path: Path) -> None:
    up = _uploads(tmp_path, max_file_bytes=1000)
    read: list[int] = []
    with pytest.raises(UploadError) as err:
        await up.upload_stream("u1", "big.txt", _pieces(5, 100, read), declared_size=5000)
    assert err.value.status == 413 and read == []


async def test_a_wrong_file_type_stops_at_its_first_bytes(tmp_path: Path) -> None:
    up = _uploads(tmp_path)
    read: list[int] = []
    with pytest.raises(UploadError) as err:
        await up.upload_stream("u1", "scan.pdf", _pieces(20, 1000, read))
    assert err.value.status == 415 and len(read) == 1
    assert _files(tmp_path) == []


async def test_a_normal_streamed_upload_is_kept_with_its_size_and_hash(tmp_path: Path) -> None:
    up = _uploads(tmp_path)
    read: list[int] = []
    rec = await up.upload_stream("u1", "scan.pdf", _pieces(3, 10, read, first=b"%PDF-1.7 "), declared_size=29)
    assert rec["size"] == 29 and rec["status"] == "uploaded"
    _, path = up.locate("u1", rec["id"])
    assert path.read_bytes() == b"%PDF-1.7 " + b"x" * 20
    assert path.stat().st_mode & 0o777 == 0o600
    assert not list(path.parent.glob("*.part"))
    assert up.used_bytes("u1") == 29
    # The in-memory path (generated files) goes through the same checks and gives the same record shape.
    again = await up.upload("u1", "notes.txt", b"hello")
    assert again["size"] == 5 and up.used_bytes("u1") == 34


async def test_the_space_quota_is_per_user_and_checked_while_writing(tmp_path: Path) -> None:
    up = _uploads(tmp_path, max_bytes_per_user=2500)
    await up.upload("u1", "a.txt", b"a" * 2000)
    read: list[int] = []
    with pytest.raises(UploadError) as err:  # no declared size: refused once the written bytes pass the quota
        await up.upload_stream("u1", "b.txt", _pieces(10, 100, read))
    assert err.value.status == 409 and "space" in str(err.value) and len(read) == 6
    with pytest.raises(UploadError) as early:  # a declared size past the quota: refused before reading
        await up.upload_stream("u1", "c.txt", _pieces(10, 100, []), declared_size=1000)
    assert early.value.status == 409
    assert [f["filename"] for f in up.list("u1")] == ["a.txt"] and up.used_bytes("u1") == 2000
    assert (await up.upload("u2", "b.txt", b"b" * 2400))["size"] == 2400  # another user's space is their own


async def test_an_edit_cannot_grow_past_the_quota(tmp_path: Path) -> None:
    up = _uploads(tmp_path, max_bytes_per_user=1000)
    rec = await up.upload("u1", "a.txt", b"a" * 600)
    with pytest.raises(UploadError) as err:
        await up.edit("u1", rec["id"], lambda _p: (b"b" * 1200, None))
    assert err.value.status == 409
    assert await up.edit("u1", rec["id"], lambda _p: (b"c" * 900, "ok")) == "ok"  # still inside the space


async def test_only_so_many_uploads_of_one_user_are_written_at_once(tmp_path: Path) -> None:
    up = _uploads(tmp_path, max_concurrent_per_user=2)
    release = asyncio.Event()

    async def held() -> AsyncIterator[bytes]:
        yield b"start "
        await release.wait()
        yield b"end"

    first = asyncio.create_task(up.upload_stream("u1", "1.txt", held()))
    second = asyncio.create_task(up.upload_stream("u1", "2.txt", held()))
    for _ in range(50):
        await asyncio.sleep(0)
    with pytest.raises(UploadError) as err:
        await up.upload("u1", "3.txt", b"third")
    assert err.value.status == 429
    assert (await up.upload("u2", "x.txt", b"other user"))["size"] == 10  # another user is not held up
    release.set()
    assert {(await first)["size"], (await second)["size"]} == {9}
    assert (await up.upload("u1", "3.txt", b"third"))["size"] == 5  # slots are free again


async def test_a_dropped_connection_leaves_no_part_file_and_frees_the_space(tmp_path: Path) -> None:
    up = _uploads(tmp_path, max_concurrent_per_user=1)

    async def dropped() -> AsyncIterator[bytes]:
        yield b"x" * 100
        raise ConnectionResetError("client went away")

    with pytest.raises(ConnectionResetError):
        await up.upload_stream("u1", "a.txt", dropped())
    assert _files(tmp_path) == [] and up.used_bytes("u1") == 0
    assert (await up.upload("u1", "a.txt", b"retry"))["size"] == 5  # the concurrency slot was given back


# ------------------------------------------------------------------ the app-wide body limit


def _client(limit: int) -> TestClient:
    config = Config()
    config.api.max_request_body_bytes = limit
    return TestClient(create_app(config, MagicMock()))  # no `with`: the lifespan never runs


def test_every_route_refuses_a_body_over_the_app_limit() -> None:
    client = _client(64 * 1024)
    big = b'{"email": "a@b.co", "password": "' + b"x" * (70 * 1024) + b'"}'
    sent = client.post("/api/v1/auth/login", content=big, headers={"content-type": "application/json"})
    assert sent.status_code == 413

    def chunks():  # no Content-Length: the limit still holds on the bytes read
        yield b'{"email": "a@b.co", "password": "'
        for _ in range(80):
            yield b"x" * 1024
        yield b'"}'

    streamed = client.post("/api/v1/auth/login", content=chunks(), headers={"content-type": "application/json"})
    assert streamed.status_code == 413


def test_the_upload_route_keeps_its_own_larger_cap(tmp_path: Path) -> None:
    """A file upload is not cut off by the small app-wide JSON limit; its own cap (MAX_FILE_BYTES) applies."""
    from types import SimpleNamespace

    from fastapi import FastAPI, Request

    from pai.api.routes import documents as routes

    up = _uploads(tmp_path)
    app = FastAPI(max_body_size=64 * 1024)

    @app.middleware("http")
    async def auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "u1"
        return await call_next(request)

    app.include_router(routes.router, prefix="/api/v1")
    app.state.context = SimpleNamespace(orchestrator=SimpleNamespace(documents=SimpleNamespace(uploads=up)))
    with TestClient(app) as client:
        ok = client.post("/api/v1/documents/uploads?filename=big.txt", content=b"x" * (200 * 1024))
        assert ok.status_code == 200, ok.text
        assert ok.json()["size"] == 200 * 1024
        assert client.post("/api/v1/documents/search", json={"query": "x" * (70 * 1024)}).status_code == 413
    assert Config().api.max_request_body_bytes == 4 * 1024 * 1024
