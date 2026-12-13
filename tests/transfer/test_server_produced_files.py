"""A file the SERVER makes (artifact.create) is held in the ArtifactStore and can be copied server -> device."""

import asyncio
import hashlib
from types import SimpleNamespace

import pytest

from pai.planning.artifacts import SERVER_DEVICE, file_from_output, file_reference_problem, is_file_ref_target
from pai.transfer.artifacts import ArtifactError, ArtifactStore
from pai.transfer.builtins import build_transfer_capabilities
from pai.transfer.service import SERVER, TransferError, TransferService
from pai.transfer.staging import FileStager

USER, OTHER = "u1", "u2"


class Fleet:
    def __init__(self, connected=True):
        self.sent, self.connected = [], connected
        self.table = {
            "laptop": SimpleNamespace(id="laptop", name="Laptop", type="linux", user_id=USER, allow_remote_invoke=True)
        }

    async def get(self, i):
        return self.table.get(i)

    async def is_connected(self, i):
        return self.connected and i in self.table

    async def list_devices(self, u):
        return [d for d in self.table.values() if d.user_id == u]

    async def send(self, did, frame):
        self.sent.append((did, frame))


def make(tmp_path, **fleet):
    store = ArtifactStore(tmp_path / "art")
    store.start()
    (tmp_path / "x").mkdir()
    svc = TransferService(directory=tmp_path / "x", devices=Fleet(**fleet), artifacts=store)
    caps = {c.id: c for c in build_transfer_capabilities(svc, store)}
    return svc, store, caps


def run(coro):
    return asyncio.run(coro)


def test_file_create_holds_a_file_for_the_owner_only(tmp_path):
    _, store, caps = make(tmp_path)
    out = run(caps["artifact.create"].handler({"name": "../etc/report.txt", "content": "hello"}, user_id=USER))
    assert out["name"] == "report.txt" and out["size_bytes"] == 5 and out["file"].startswith("art_")
    assert out["sha256"] == hashlib.sha256(b"hello").hexdigest() and out["media_type"] == "text/plain"
    art = store.get(USER, out["file"])
    assert art.path.read_bytes() == b"hello" and oct(art.path.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(ArtifactError):
        store.get(OTHER, out["file"])


def test_file_create_limits(tmp_path):
    _, _store, caps = make(tmp_path)
    with pytest.raises(ValueError):
        run(caps["artifact.create"].handler({"name": "a.txt", "content": "x" * (256 * 1024 + 1)}, user_id=USER))
    with pytest.raises(ValueError):
        run(caps["artifact.create"].handler({"name": "a.txt", "content": 5}, user_id=USER))
    for i in range(20):
        run(caps["artifact.create"].handler({"name": f"{i}.txt", "content": "x"}, user_id=USER))
    with pytest.raises(ValueError):
        run(caps["artifact.create"].handler({"name": "more.txt", "content": "x"}, user_id=USER))
    assert not list((tmp_path / "art").glob("art_tmp_*"))  # the failed one left nothing behind


def test_the_output_is_a_server_file_handle(tmp_path):
    _, _, caps = make(tmp_path)
    out = run(caps["artifact.create"].handler({"name": "r.txt", "content": "hi"}, user_id=USER))
    fh = file_from_output("artifact.create", out, "self", "t1")
    assert fh.device_id == SERVER_DEVICE and fh.path == out["file"] and fh.name == "r.txt"
    assert is_file_ref_target(fh, "") and is_file_ref_target(fh, "/file") and not is_file_ref_target(fh, "/name")
    assert file_from_output("artifact.create", {"file": "/etc/passwd"}, "self", "t1") is None  # only artifact ids
    assert file_reference_problem("artifact.create", "files.copy", "source", "") is None
    assert file_reference_problem("artifact.create", "calc.eval", "expression", "") is not None


def test_server_to_device_copy_serves_the_held_file(tmp_path):
    svc, store, _caps = make(tmp_path)
    art = store.create(USER, b"payload", name="r.txt")
    view = run(svc.create(USER, from_device=SERVER, to_device="laptop", path=art.id))
    assert view["status"] == "ready" and view["from_name"] == "the server" and view["filename"] == "r.txt"
    ((_, frame),) = [(d, f) for d, f in svc._devices.sent if f["type"] == "transfer.download"]
    assert frame["type"] == "transfer.download" and frame["sha256"] == art.sha256 and frame["size"] == 7
    blob, size = svc.open_download(USER, "laptop", view["id"])
    assert blob.read_bytes() == b"payload" and size == 7
    done = run(svc.complete(USER, "laptop", view["id"], "/home/me/PAI Transfers/r.txt"))
    assert done["status"] == "done" and not blob.exists()
    assert store.get(USER, art.id).path.exists()  # the held file stays until it expires


def test_server_to_device_copy_refusals(tmp_path):
    svc, store, _ = make(tmp_path)
    art = store.create(USER, b"payload", name="r.txt")
    with pytest.raises(TransferError):  # someone else's file reads as not found
        run(svc.create(OTHER, from_device=SERVER, to_device="laptop", path=art.id))
    with pytest.raises(TransferError):  # not an artifact id at all
        run(svc.create(USER, from_device=SERVER, to_device="laptop", path="/etc/passwd"))
    with pytest.raises(TransferError):
        run(svc.create(USER, from_device=SERVER, to_device="nope", path=art.id))
    with pytest.raises(TransferError):
        run(svc.create(USER, from_device=SERVER, to_device=SERVER, path=art.id))
    svc2, store2, _ = make(tmp_path / "off", connected=False)
    a2 = store2.create(USER, b"p", name="r.txt")
    with pytest.raises(TransferError, match="offline"):
        run(svc2.create(USER, from_device=SERVER, to_device="laptop", path=a2.id))


def test_remote_switch_off_blocks_writing_to_the_device(tmp_path):
    svc, store, _ = make(tmp_path)
    svc._devices.table["laptop"].allow_remote_invoke = False
    art = store.create(USER, b"payload", name="r.txt")
    with pytest.raises(TransferError):
        run(svc.create(USER, from_device=SERVER, to_device="laptop", path=art.id, source_device_id="phone"))


def test_transfer_send_accepts_the_server_as_source(tmp_path):
    _svc, store, caps = make(tmp_path)
    art = store.create(USER, b"payload", name="r.txt")
    out = run(
        caps["transfer.send"].handler({"path": art.id, "from_device": "server", "to_device": "laptop"}, user_id=USER)
    )
    assert out["status"] == "ready" and out["from_device"] == SERVER


def test_the_stager_copies_from_the_server_to_the_task_device(tmp_path):
    svc, store, caps = make(tmp_path)
    art = store.create(USER, b"payload", name="r.txt")
    seen = []

    async def run_task(spec, context, wait):
        seen.append(spec)
        view = await caps["transfer.send"].handler(spec.parameters, user_id=USER)
        await svc.complete(USER, "laptop", view["id"], "/home/me/PAI Transfers/r.txt")
        return SimpleNamespace(success=True, output=view, error=None)

    from pai.planning.models import TaskSpec

    spec = TaskSpec(
        id="t2",
        capability="files.read",
        parameters={"path": art.id},
        depends_on=["t1"],
        metadata={"file_refs": {"path": SERVER_DEVICE}},
    )
    out = run(
        FileStager(service=svc, run_task=run_task, poll_seconds=0.01).stage(
            spec, "laptop", SimpleNamespace(user_id=USER)
        )
    )
    assert seen[0].capability == "transfer.send"
    assert seen[0].parameters == {"path": art.id, "from_device": "server", "to_device": "laptop"}
    assert out.parameters["path"] == "/home/me/PAI Transfers/r.txt" and out.metadata["file_refs"] == {"path": "laptop"}


def test_files_create_joins_content_parts_after_a_blank_line(tmp_path):
    _, store, caps = make(tmp_path)
    out = run(
        caps["artifact.create"].handler(
            {"name": "r.txt", "content": "one", "content_2": "two", "content_3": "three"}, user_id=USER
        )
    )
    assert store.get(USER, out["file"]).path.read_bytes() == b"one\n\ntwo\n\nthree"
    with pytest.raises(ValueError):
        run(caps["artifact.create"].handler({"name": "r.txt", "content": "a", "content_2": 5}, user_id=USER))


def test_the_admin_snapshot_has_metadata_only(tmp_path):
    from pai.transfer.artifacts import ArtifactStore

    store = ArtifactStore(tmp_path / "a")
    store.start()
    art = store.create(USER, b"secret text", name="r.txt")
    (item,) = store.snapshot()
    assert item["id"] == art.id and item["user_id"] == USER and item["size_bytes"] == 11
    assert "secret" not in str(item) and str(tmp_path) not in str(item) and 0 < item["expires_in_seconds"] <= 3600


def test_a_created_file_records_the_task_and_request_that_made_it(tmp_path):
    _svc, store, caps = make(tmp_path)
    task = SimpleNamespace(id="rt-1", name="Write the report", idempotency_key="req-42:task_3")
    run(caps["artifact.create"].handler({"name": "r.txt", "content": "x"}, user_id=USER, task=task))
    (item,) = store.snapshot()
    assert item["origin"] == {
        "capability": "artifact.create",
        "task_id": "rt-1",
        "task_name": "Write the report",
        "spec_id": "task_3",
        "request_id": "req-42",
    }
