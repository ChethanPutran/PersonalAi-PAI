"""A file can end on the SERVER (ArtifactStore) for a server-side task: relay leg only, no destination device."""

import asyncio
import hashlib
from types import SimpleNamespace

import pytest

from pai.transfer.artifacts import ArtifactError, ArtifactStore
from pai.transfer.builtins import build_transfer_capabilities
from pai.transfer.service import SERVER, TransferError, TransferService

USER, DATA = "u1", b"photo-bytes" * 1000
SHA = hashlib.sha256(DATA).hexdigest()


class Fleet:
    def __init__(self):
        self.sent = []
        self.table = {
            "phone": SimpleNamespace(id="phone", name="Phone", type="mobile", user_id=USER, allow_remote_invoke=True)
        }

    async def get(self, i):
        return self.table.get(i)

    async def is_connected(self, i):
        return i in self.table

    async def list_devices(self, u):
        return list(self.table.values())

    async def send(self, did, frame):
        self.sent.append((did, frame["type"]))


def make(tmp_path, with_store=True):
    store = ArtifactStore(tmp_path / "art") if with_store else None
    if store:
        store.start()
    svc = TransferService(directory=tmp_path / "x", devices=Fleet(), artifacts=store)
    (tmp_path / "x").mkdir()
    return svc, store


def upload(svc, tid, device="phone", user=USER):
    async def go():
        await svc.begin(user, device, tid, size=len(DATA), sha256=SHA, filename="IMG_1.jpg")
        await svc.put_chunk(user, device, tid, 0, DATA)
        return await svc.finish_upload(user, device, tid)

    return asyncio.run(go())


def test_the_upload_becomes_an_artifact_and_no_second_leg_starts(tmp_path):
    svc, store = make(tmp_path)
    view = asyncio.run(svc.create(USER, from_device="phone", to_device=SERVER, path="/data/IMG_1.jpg"))
    assert view["to_name"] == "the server"
    done = upload(svc, view["id"])
    assert done["status"] == "done" and done["saved_as"].startswith("art_")
    art = store.get(USER, done["saved_as"])
    assert (art.name, art.size, art.sha256, art.media_type) == ("IMG_1.jpg", len(DATA), SHA, "image/jpeg")
    assert art.path.read_bytes() == DATA and oct(art.path.stat().st_mode & 0o777) == "0o600"
    assert not any(t == "transfer.download" for _, t in svc._devices.sent)
    assert not (tmp_path / "x" / f"{view['id']}.part").exists()


def test_a_server_without_a_store_refuses(tmp_path):
    svc, _ = make(tmp_path, with_store=False)
    with pytest.raises(TransferError):
        asyncio.run(svc.create(USER, from_device="phone", to_device=SERVER, path="/data/IMG_1.jpg"))


def test_artifacts_belong_to_their_owner_and_expire(tmp_path):
    now = [1000.0]
    store = ArtifactStore(tmp_path / "a", ttl_seconds=60, clock=lambda: now[0])
    store.start()
    blob = tmp_path / "b"
    blob.write_bytes(b"x")
    art = store.add(USER, blob, name="n.txt", sha256="0" * 64, size=1)
    assert store.get(USER, art.id).path.exists()
    with pytest.raises(ArtifactError):
        store.get("someone-else", art.id)
    with pytest.raises(ArtifactError):
        store.get(USER, "../etc/passwd")
    now[0] += 61
    with pytest.raises(ArtifactError):
        store.get(USER, art.id)
    assert not art.path.exists()


def test_file_inspect_reads_only_the_callers_artifacts(tmp_path):
    svc, store = make(tmp_path)
    caps = {c.id: c for c in build_transfer_capabilities(svc, store)}
    assert {"transfer.stage", "artifact.inspect"} <= set(caps) and caps["transfer.stage"].requires_confirmation
    assert "artifact.inspect" not in {c.id for c in build_transfer_capabilities(svc)}
    view = asyncio.run(
        caps["transfer.stage"].handler({"path": "/data/IMG_1.jpg", "from_device": "phone"}, user_id=USER)
    )
    art_id = upload(svc, view["id"])["saved_as"]
    out = asyncio.run(caps["artifact.inspect"].handler({"file": art_id}, user_id=USER))
    assert out == {"name": "IMG_1.jpg", "size_bytes": len(DATA), "media_type": "image/jpeg", "sha256": SHA}
    import jsonschema

    jsonschema.validate(out, caps["artifact.inspect"].output)
    with pytest.raises(ValueError):
        asyncio.run(caps["artifact.inspect"].handler({"file": art_id}, user_id="other"))
