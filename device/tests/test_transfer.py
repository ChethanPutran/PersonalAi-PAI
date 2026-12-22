"""Receiving and sending one file on this device: its own folder rules, checksums, resume, no overwrite."""

import hashlib
import os
import stat

import httpx
import pytest

from pai_device.transfer.handler import TransferHandler, clean_name, unique_target

DATA = bytes(range(256)) * 100  # 25.6 KB
SHA = hashlib.sha256(DATA).hexdigest()


class FakeClient:
    """Stands in for the backend's /transfers API."""

    def __init__(self, blob=DATA):
        self.blob = blob
        self.uploaded = bytearray()
        self.begun = None
        self.finished = False
        self.completed = None
        self.failed = None
        self.fail_chunks = 0
        self.fail_download_after = None
        self.downloads = []

    async def begin(self, tid, size, sha256, filename):
        self.begun = (size, sha256, filename)
        return {"received": len(self.uploaded)}

    async def get(self, tid):
        return {"received": len(self.uploaded)}

    async def put_chunk(self, tid, offset, data):
        if self.fail_chunks:
            self.fail_chunks -= 1
            raise httpx.ConnectError("boom")
        assert offset == len(self.uploaded), (offset, len(self.uploaded))
        self.uploaded += data
        return len(self.uploaded)

    async def finish(self, tid):
        self.finished = True

    async def complete(self, tid, saved_as):
        self.completed = saved_as

    async def fail(self, tid, reason):
        self.failed = reason

    async def download(self, tid, offset=0, block=1024 * 1024):
        self.downloads.append(offset)
        step = 5000
        sent = 0
        for i in range(offset, len(self.blob), step):
            if self.fail_download_after is not None and sent >= self.fail_download_after:
                self.fail_download_after = None
                raise httpx.ReadError("connection dropped")
            yield self.blob[i : i + step]
            sent += step


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


async def no_sleep(_):
    return None


def handler(client, values=None, **kw):
    # A device that has the Files plugin with the home folder allowed (transfers have no default-folder fallback).
    if values is None:
        values = {"allowedPaths": [os.environ["HOME"]], "deniedPaths": [], "readOnly": False}
    return TransferHandler(client, lambda: values, sleep=no_sleep, **kw)


def recv_msg(**kw):
    return {
        "type": "transfer.download",
        "transfer_id": "xfer_0123456789abcdef",
        "filename": "model.bin",
        "size": len(DATA),
        "sha256": SHA,
        "dest_path": None,
        **kw,
    }


# ------------------------------------------------------------------ receiving


@pytest.mark.asyncio
async def test_a_file_lands_in_pai_transfers_with_the_right_content_and_is_not_executable(home):
    c = FakeClient()
    await handler(c).handle(recv_msg())
    final = home / "PAI Transfers" / "model.bin"
    assert final.read_bytes() == DATA and c.completed == str(final) and c.failed is None
    assert not (final.stat().st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
    assert not list((home / "PAI Transfers").glob(".pai-*"))  # no partial file left


@pytest.mark.asyncio
async def test_an_existing_file_is_never_overwritten(home):
    d = home / "PAI Transfers"
    d.mkdir()
    (d / "model.bin").write_bytes(b"precious")
    c = FakeClient()
    await handler(c).handle(recv_msg())
    assert (d / "model.bin").read_bytes() == b"precious"
    assert (d / "model (1).bin").read_bytes() == DATA and c.completed.endswith("model (1).bin")


@pytest.mark.asyncio
async def test_a_wrong_checksum_is_discarded_and_reported(home):
    c = FakeClient(blob=DATA[:-1] + b"X")
    await handler(c).handle(recv_msg())
    assert "checksum" in c.failed and c.completed is None
    assert not list((home / "PAI Transfers").glob("*"))


@pytest.mark.asyncio
async def test_a_dropped_connection_resumes_from_what_was_already_written(home):
    c = FakeClient()
    c.fail_download_after = 10000
    await handler(c).handle(recv_msg())
    assert c.completed and (home / "PAI Transfers" / "model.bin").read_bytes() == DATA
    assert c.downloads[0] == 0 and c.downloads[1] == 10000  # the second request started at the offset


@pytest.mark.asyncio
async def test_destination_can_be_a_folder_or_a_file_path_inside_allowed_places(home):
    (home / "Documents").mkdir()
    c = FakeClient()
    await handler(c).handle(recv_msg(dest_path=str(home / "Documents") + "/"))
    assert (home / "Documents" / "model.bin").exists()
    c2 = FakeClient()
    await handler(c2).handle(recv_msg(dest_path=str(home / "Documents" / "renamed.bin")))
    assert (home / "Documents" / "renamed.bin").read_bytes() == DATA


@pytest.mark.parametrize("dest", ["/etc/cron.d/", "~/.ssh/", "/proc/"])
@pytest.mark.asyncio
async def test_system_and_secret_destinations_are_refused(home, dest):
    c = FakeClient()
    await handler(c).handle(recv_msg(dest_path=os.path.expanduser(dest)))
    assert c.completed is None and "will not save a file there" in c.failed


@pytest.mark.asyncio
async def test_the_files_plugin_folder_rules_apply_including_read_only(home):
    ok = home / "inbox"
    ok.mkdir()
    values = {"allowedPaths": [str(ok)], "deniedPaths": [], "readOnly": False}
    c = FakeClient()
    await handler(c, values).handle(recv_msg(dest_path=str(home / "elsewhere") + "/"))
    assert c.failed and c.completed is None
    c2 = FakeClient()
    await handler(c2, values).handle(recv_msg(dest_path=str(ok) + "/"))
    assert c2.completed
    ro = {**values, "readOnly": True}
    c3 = FakeClient()
    await handler(c3, ro).handle(recv_msg(dest_path=str(ok) + "/"))
    assert c3.completed is None and c3.failed  # read-only means nothing may be written


@pytest.mark.asyncio
async def test_a_too_big_or_invalid_transfer_is_refused_before_anything_is_written(home):
    c = FakeClient()
    await handler(c, max_bytes=1000).handle(recv_msg())
    assert "larger" in c.failed
    c2 = FakeClient()
    await handler(c2).handle(recv_msg(sha256="short"))
    assert "invalid" in c2.failed
    assert not (home / "PAI Transfers").exists()


def test_names_are_plain():
    assert (
        clean_name("../../etc/passwd") == "passwd"
        and clean_name("a\x00b<>.txt") == "ab.txt"
        and clean_name("...") == "file"
    )


def test_unique_target_counts_up(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "a (1).txt").write_text("x")
    assert unique_target(str(tmp_path), "a.txt").endswith("a (2).txt")


# ------------------------------------------------------------------ sending


def upload_msg(path, **kw):
    return {"type": "transfer.upload", "transfer_id": "xfer_0123456789abcdef", "path": str(path), **kw}


@pytest.mark.asyncio
async def test_a_file_is_announced_with_its_checksum_and_sent_whole(home):
    f = home / "runs" / "model.bin"
    f.parent.mkdir()
    f.write_bytes(DATA)
    c = FakeClient()
    await handler(c).handle(upload_msg(f))
    assert c.begun == (len(DATA), SHA, "model.bin") and bytes(c.uploaded) == DATA and c.finished and c.failed is None


@pytest.mark.asyncio
async def test_an_upload_survives_a_failed_chunk_and_continues_where_the_server_got_to(home):
    f = home / "m.bin"
    f.write_bytes(DATA)
    c = FakeClient()
    c.fail_chunks = 2
    await handler(c).handle(upload_msg(f))
    assert bytes(c.uploaded) == DATA and c.finished


@pytest.mark.parametrize(
    "make,why",
    [
        (lambda h: h / ".ssh" / "id_rsa", "secrets"),
        (lambda h: h / "missing.bin", "does not exist"),
        (lambda h: h, "not a regular file"),
    ],
)
@pytest.mark.asyncio
async def test_files_this_device_must_not_send_are_refused(home, make, why):
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text("KEY")
    c = FakeClient()
    await handler(c).handle(upload_msg(make(home)))
    assert why in c.failed and not c.uploaded and not c.finished


@pytest.mark.asyncio
async def test_system_files_and_oversized_files_are_refused(home):
    c = FakeClient()
    await handler(c).handle(upload_msg("/etc/passwd"))
    assert "not allowed" in c.failed
    f = home / "big.bin"
    f.write_bytes(b"x" * 5000)
    c2 = FakeClient()
    await handler(c2, max_bytes=1000).handle(upload_msg(f))
    assert "larger" in c2.failed and not c2.uploaded


@pytest.mark.asyncio
async def test_a_symlink_out_of_the_allowed_place_is_not_followed(home):
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_rsa").write_text("KEY")
    link = home / "innocent.txt"
    link.symlink_to(home / ".ssh" / "id_rsa")
    c = FakeClient()
    await handler(c).handle(upload_msg(link))
    assert "secrets" in c.failed and not c.uploaded


# ---- the Files plugin is required, and there is no default-folder fallback -------------------------------------


@pytest.mark.asyncio
async def test_without_the_files_plugin_nothing_is_sent_or_received(home):
    (home / "a.txt").write_bytes(DATA)
    c = FakeClient()
    await handler(c, files_installed=lambda: False).handle(recv_msg())
    assert c.completed is None and "needs the Files plugin" in c.failed
    c2 = FakeClient()
    await handler(c2, files_installed=lambda: False).handle(upload_msg(str(home / "a.txt")))
    assert "needs the Files plugin" in c2.failed


@pytest.mark.asyncio
async def test_plugin_without_allowed_folders_sends_nothing_but_still_receives_into_the_inbox(home):
    (home / "a.txt").write_bytes(DATA)
    empty = {"allowedPaths": [], "deniedPaths": [], "readOnly": False}
    c = FakeClient()
    await handler(c, empty).handle(upload_msg(str(home / "a.txt")))  # home is NOT a default any more
    assert "no folder is allowed" in c.failed
    c2 = FakeClient()
    await handler(c2, empty).handle(recv_msg(dest_path=str(home / "elsewhere") + "/"))
    assert c2.completed is None and "no folder is allowed" not in (c2.failed or "") and c2.failed
    c3 = FakeClient()
    await handler(c3, empty).handle(recv_msg())  # PAI's own inbox
    assert c3.completed
    ro = {**empty, "readOnly": True}
    c4 = FakeClient()
    await handler(c4, ro).handle(recv_msg())
    assert c4.completed is None and c4.failed  # read-only still wins


# ------------------------------------------------------------------ pause and resume

TID = "xfer_0123456789abcdef"


class PausingClient(FakeClient):
    """Pauses the handler (as a ``transfer.pause`` frame would) after ``after`` blocks or chunks."""

    def __init__(self, after: int, **kw):
        super().__init__(**kw)
        self.after = after
        self.handler = None
        self.status = "uploading"

    async def get(self, tid):
        return {"received": len(self.uploaded), "status": self.status}

    async def put_chunk(self, tid, offset, data):
        received = await super().put_chunk(tid, offset, data)
        self.after -= 1
        if self.after == 0:
            await self.handler.handle({"type": "transfer.pause", "transfer_id": tid})
        return received

    async def download(self, tid, offset=0, block=1024 * 1024):
        async for b in super().download(tid, offset, block):
            yield b
            self.after -= 1
            if self.after == 0:
                await self.handler.handle({"type": "transfer.pause", "transfer_id": tid})


@pytest.mark.asyncio
async def test_a_paused_download_keeps_its_partial_copy_and_resumes_from_it(home):
    c = PausingClient(after=2)
    h = c.handler = handler(c)
    await h.handle(recv_msg())
    assert c.failed is None and c.completed is None  # a pause is not a failure
    parts = list((home / "PAI Transfers").glob(".pai-*.part"))
    assert len(parts) == 1 and 0 < parts[0].stat().st_size < len(DATA)
    kept = parts[0].stat().st_size
    await h.handle(recv_msg())  # Resume: the server sends the download frame again
    assert c.completed and (home / "PAI Transfers" / "model.bin").read_bytes() == DATA
    assert c.downloads[-1] == kept  # continued with a Range from what it already had
    assert not list((home / "PAI Transfers").glob(".pai-*"))


@pytest.mark.asyncio
async def test_a_paused_upload_stops_between_chunks_and_resumes_where_the_server_got_to(home, monkeypatch):
    import pai_device.transfer.handler as mod

    monkeypatch.setattr(mod, "CHUNK", 5000)
    f = home / "m.bin"
    f.write_bytes(DATA)
    c = PausingClient(after=2)
    h = c.handler = handler(c)
    await h.handle(upload_msg(f))
    assert c.failed is None and not c.finished and len(c.uploaded) == 10000
    await h.handle(upload_msg(f))  # Resume
    assert bytes(c.uploaded) == DATA and c.finished and c.failed is None


@pytest.mark.asyncio
async def test_a_device_that_missed_the_pause_frame_stops_quietly_when_the_server_refuses(home):
    f = home / "m.bin"
    f.write_bytes(DATA)

    class Refusing(PausingClient):
        async def put_chunk(self, tid, offset, data):
            self.status = "paused"
            req = httpx.Request("PUT", "http://x/transfers/t/chunk")
            raise httpx.HTTPStatusError("conflict", request=req, response=httpx.Response(409, request=req))

    c = Refusing(after=99)
    await handler(c).handle(upload_msg(f))
    assert c.failed is None and not c.finished


@pytest.mark.asyncio
async def test_a_conflict_that_is_not_a_pause_still_fails_the_transfer(home):
    f = home / "m.bin"
    f.write_bytes(DATA)

    class Refusing(PausingClient):
        async def put_chunk(self, tid, offset, data):
            req = httpx.Request("PUT", "http://x/transfers/t/chunk")
            raise httpx.HTTPStatusError("conflict", request=req, response=httpx.Response(409, request=req))

    c = Refusing(after=99)
    c.status = "cancelled"
    await handler(c).handle(upload_msg(f))
    assert c.failed and not c.finished


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["../../evil", "a/b", "x" * 80, "id with space"])
async def test_a_transfer_id_that_is_not_a_plain_token_is_ignored(home, bad):
    c = FakeClient()
    await handler(c).handle(recv_msg(transfer_id=bad))
    assert c.completed is None and c.failed is None
    assert not (home / "PAI Transfers").exists() or not list((home / "PAI Transfers").iterdir())
