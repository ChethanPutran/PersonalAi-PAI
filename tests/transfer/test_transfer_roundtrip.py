"""The real sender and receiver from pai-device talking to the real TransferService (no HTTP in between):
the whole path a file takes, and what happens when either end says no."""

import asyncio
import hashlib
from types import SimpleNamespace

import pytest

pytest.importorskip("pai_device")
from pai.transfer.service import TransferService
from pai_device.transfer.handler import TransferHandler

DATA = bytes(range(256)) * 4096  # 1 MiB
USER = "u1"


class Adapter:
    """What TransferClient does over HTTP, done by calling the service directly."""

    def __init__(self, svc, device):
        self.svc, self.device = svc, device

    async def begin(self, tid, size, sha256, filename):
        return await self.svc.begin(USER, self.device, tid, size=size, sha256=sha256, filename=filename)

    async def get(self, tid):
        return self.svc.get(USER, tid)

    async def put_chunk(self, tid, offset, data):
        return await self.svc.put_chunk(USER, self.device, tid, offset, data)

    async def finish(self, tid):
        return await self.svc.finish_upload(USER, self.device, tid)

    async def complete(self, tid, saved_as):
        return await self.svc.complete(USER, self.device, tid, saved_as)

    async def fail(self, tid, reason):
        return await self.svc.fail(USER, self.device, tid, reason)

    async def download(self, tid, offset=0, block=256 * 1024):
        path, _ = self.svc.open_download(USER, self.device, tid)
        with open(path, "rb") as f:
            f.seek(offset)
            while True:
                b = f.read(block)
                if not b:
                    return
                yield b


class Fleet:
    """Devices manager whose send() delivers the frame to that device's real handler."""

    def __init__(self):
        self.handlers = {}
        self.table = {
            "srv": SimpleNamespace(id="srv", name="GPU server", type="server", user_id=USER, allow_remote_invoke=True),
            "phone": SimpleNamespace(id="phone", name="Laptop", type="desktop", user_id=USER, allow_remote_invoke=True),
        }
        self.frames = []
        self.all_frames = []
        self._tasks: set[asyncio.Task] = set()

    async def get(self, i):
        return self.table.get(i)

    async def is_connected(self, i):
        return i in self.handlers

    async def list_devices(self, u):
        return list(self.table.values())

    async def send(self, did, frame):
        self.all_frames.append((did, frame))
        if frame["type"] in (
            "transfer.upload",
            "transfer.download",
        ):  # progress frames are for the app, not the file handler
            self.frames.append((did, frame["type"]))
            task = asyncio.create_task(self.handlers[did].handle(frame))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)


class Notifier:
    def __init__(self):
        self.sent = []

    async def notify(self, user_id, title, body, data):
        self.sent.append((title, body))


async def until(svc, tid, states, timeout=5.0):
    end = asyncio.get_running_loop().time() + timeout
    while svc.get(USER, tid)["status"] not in states:
        if asyncio.get_running_loop().time() > end:
            raise AssertionError(svc.get(USER, tid))
        await asyncio.sleep(0.01)
    return svc.get(USER, tid)


@pytest.fixture
def world(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    fleet, note = Fleet(), Notifier()
    svc = TransferService(directory=tmp_path / "relay", devices=fleet, notifier=note, max_bytes=10 * 1024 * 1024)
    (tmp_path / "relay").mkdir()
    values = {
        "srv": {"allowedPaths": [str(src)], "deniedPaths": [], "readOnly": False},
        "phone": {"allowedPaths": [str(dst)], "deniedPaths": [], "readOnly": False},
    }
    for dev in ("srv", "phone"):
        fleet.handlers[dev] = TransferHandler(Adapter(svc, dev), lambda d=dev: values[d])
    return SimpleNamespace(svc=svc, fleet=fleet, note=note, src=src, dst=dst, values=values, relay=tmp_path / "relay")


@pytest.mark.asyncio
async def test_a_file_goes_from_one_device_to_another_and_the_relay_copy_is_gone(world):
    f = world.src / "model.bin"
    f.write_bytes(DATA)
    v = await world.svc.create(
        USER,
        from_device="srv",
        to_device="phone",
        path=str(f),
        dest_path=str(world.dst) + "/",
        source_device_id="phone",
    )
    done = await until(world.svc, v["id"], ("done", "failed"))
    assert done["status"] == "done", done
    assert (world.dst / "model.bin").read_bytes() == DATA
    assert hashlib.sha256((world.dst / "model.bin").read_bytes()).hexdigest() == hashlib.sha256(DATA).hexdigest()
    assert not list(world.relay.glob("*.part"))
    assert [t for _, t in world.fleet.frames] == ["transfer.upload", "transfer.download"]
    assert "arrived" in world.note.sent[-1][0]


@pytest.mark.asyncio
async def test_a_source_that_refuses_fails_the_transfer_and_the_destination_is_never_bothered(world):
    outside = world.src.parent / "secret.txt"
    outside.write_text("x")  # not inside the source's allowed folder
    v = await world.svc.create(USER, from_device="srv", to_device="phone", path=str(outside), source_device_id="phone")
    done = await until(world.svc, v["id"], ("done", "failed"))
    assert done["status"] == "failed" and "will not send" in done["error"]
    assert [t for _, t in world.fleet.frames] == ["transfer.upload"]
    assert "was not sent" in world.note.sent[-1][0]


@pytest.mark.asyncio
async def test_a_destination_that_refuses_fails_the_transfer_and_the_relay_copy_is_deleted(world):
    f = world.src / "model.bin"
    f.write_bytes(DATA)
    world.values["phone"]["readOnly"] = True  # the phone's owner made it read-only
    v = await world.svc.create(
        USER,
        from_device="srv",
        to_device="phone",
        path=str(f),
        dest_path=str(world.dst) + "/",
        source_device_id="phone",
    )
    done = await until(world.svc, v["id"], ("done", "failed"))
    assert done["status"] == "failed" and "will not save a file there" in done["error"]
    assert not list(world.dst.iterdir()) and not list(world.relay.glob("*.part"))


@pytest.mark.asyncio
async def test_a_file_over_the_limit_never_reaches_the_server(world):
    f = world.src / "huge.bin"
    f.write_bytes(b"x" * (11 * 1024 * 1024))
    v = await world.svc.create(USER, from_device="srv", to_device="phone", path=str(f), source_device_id="phone")
    done = await until(world.svc, v["id"], ("done", "failed"))
    assert done["status"] == "failed" and "larger" in done["error"] and not list(world.relay.glob("*.part"))
