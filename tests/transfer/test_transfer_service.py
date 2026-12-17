"""Transfers: the broker's rules (who may do what, checksums, resume, cleanup) and its HTTP surface."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pai.api.routes import transfers as routes
from pai.security.consent.binding import BindingMode, ParamBinding, binding_allowed
from pai.transfer.handlers import build_transfer_capabilities
from pai.transfer.service import PAUSED_TTL, TransferError, TransferService

T0 = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
DATA = bytes(range(256)) * 40  # 10 KiB
SHA = hashlib.sha256(DATA).hexdigest()


class Clock:
    now = T0

    def __call__(self):
        return self.now


class Devices:
    def __init__(self):
        self.sent = []
        self.online = {"srv": True, "phone": True, "locked": True}
        self.table = {
            "srv": SimpleNamespace(
                id="srv",
                name="GPU server",
                device_type="server",
                user_id="u1",
                allow_remote_invoke=True,
                metadata={"features": ["transfer.pause"]},
            ),
            "phone": SimpleNamespace(
                id="phone",
                name="Phone",
                device_type="phone",
                user_id="u1",
                allow_remote_invoke=True,
                metadata={"features": ["transfer.pause"]},
            ),
            "locked": SimpleNamespace(
                id="locked", name="Locked", device_type="server", user_id="u1", allow_remote_invoke=False
            ),
            "theirs": SimpleNamespace(
                id="theirs", name="Theirs", device_type="server", user_id="u2", allow_remote_invoke=True
            ),
        }

    async def get(self, i):
        return self.table.get(i)

    async def is_connected(self, i):
        return self.online.get(i, False)

    async def list_devices(self, u):
        return [d for d in self.table.values() if d.user_id == u]

    async def send(self, did, frame):
        if not self.online.get(did):
            raise RuntimeError("offline")
        self.sent.append((did, frame))


class Notifier:
    def __init__(self):
        self.sent = []

    async def notify(self, user_id, title, body, data):
        self.sent.append((user_id, title, body, data))


@pytest.fixture
def env(tmp_path):
    devs, note, clock = Devices(), Notifier(), Clock()
    clock.now = T0
    svc = TransferService(directory=tmp_path / "xfer", devices=devs, notifier=note, clock=clock, max_bytes=50_000)
    (tmp_path / "xfer").mkdir()
    return svc, devs, note, clock, tmp_path / "xfer"


async def start(svc, **kw):
    args = dict(from_device="srv", to_device="phone", path="/home/me/model.bin", source_device_id="phone")
    args.update(kw)
    return await svc.create("u1", **args)


async def upload(svc, tid, data=DATA, sha=SHA, device="srv"):
    await svc.begin("u1", device, tid, size=len(data), sha256=sha, filename="model.bin")
    await svc.put_chunk("u1", device, tid, 0, data)
    return await svc.finish_upload("u1", device, tid)


# ------------------------------------------------------------------ the happy path


@pytest.mark.asyncio
async def test_full_transfer_source_uploads_destination_downloads_and_the_relay_copy_is_deleted(env):
    svc, devs, note, _, d = env
    v = await start(svc)
    assert (
        devs.sent[0][0] == "srv"
        and devs.sent[0][1]["type"] == "transfer.upload"
        and devs.sent[0][1]["path"] == "/home/me/model.bin"
    )
    await svc.begin("u1", "srv", v["id"], size=len(DATA), sha256=SHA, filename="../../etc/passwd")
    assert svc.get("u1", v["id"])["filename"] == "passwd"  # only a plain name survives
    await svc.put_chunk("u1", "srv", v["id"], 0, DATA[:4000])
    await svc.put_chunk("u1", "srv", v["id"], 4000, DATA[4000:])
    ready = await svc.finish_upload("u1", "srv", v["id"])
    assert ready["status"] == "ready" and (d / f"{v['id']}.part").exists()
    did, frame = devs.sent[-1]
    assert (
        did == "phone"
        and frame["type"] == "transfer.download"
        and frame["sha256"] == SHA
        and frame["size"] == len(DATA)
    )
    path, size = svc.open_download("u1", "phone", v["id"])
    assert path.read_bytes() == DATA and size == len(DATA)
    done = await svc.complete("u1", "phone", v["id"], "/home/me/PAI Transfers/model.bin")
    assert done["status"] == "done" and not (d / f"{v['id']}.part").exists()
    assert "arrived" in note.sent[-1][1] or "arrived" in note.sent[-1][2] or "arrived" in note.sent[-1][1]


# ------------------------------------------------------------------ who may start one


@pytest.mark.asyncio
async def test_both_devices_must_be_the_users_online_and_different(env):
    svc, devs, _, _, _ = env
    with pytest.raises(TransferError, match="two different"):
        await start(svc, to_device="srv")
    with pytest.raises(TransferError, match="not found"):
        await start(svc, to_device="theirs")
    devs.online["phone"] = False
    with pytest.raises(TransferError, match="offline"):
        await start(svc)


@pytest.mark.asyncio
async def test_remote_use_must_be_allowed_on_both_ends_unless_the_request_comes_from_one(env):
    svc, _, _, _, _ = env
    with pytest.raises(TransferError, match="turned off"):
        await start(svc, to_device="locked")  # asked from the phone
    assert (await start(svc, to_device="locked", source_device_id="locked"))["status"] == "requested"


@pytest.mark.parametrize("path", ["relative.bin", "/a/../etc/shadow", "/a\x00b"])
@pytest.mark.asyncio
async def test_source_paths_must_be_absolute_and_not_climb(env, path):
    svc, *_ = env
    with pytest.raises(TransferError):
        await start(svc, path=path)


@pytest.mark.asyncio
async def test_a_user_has_a_limited_number_of_transfers_in_flight(env):
    svc, *_ = env
    for _ in range(5):
        await start(svc)
    with pytest.raises(TransferError, match="in progress"):
        await start(svc)


# ------------------------------------------------------------------ integrity and abuse


@pytest.mark.asyncio
async def test_only_the_right_device_can_upload_or_download(env):
    svc, *_ = env
    v = await start(svc)
    with pytest.raises(TransferError) as e:
        await svc.begin("u1", "phone", v["id"], size=1, sha256=SHA, filename="x")
    assert e.value.status == 403
    await upload(svc, v["id"])
    with pytest.raises(TransferError) as e:
        svc.open_download("u1", "srv", v["id"])  # the source cannot download its own relay
    assert e.value.status == 403
    with pytest.raises(TransferError) as e:
        svc.open_download("u2", "phone", v["id"])  # another user: plain not found
    assert e.value.status == 404


@pytest.mark.asyncio
async def test_another_user_cannot_see_cancel_or_list_my_transfer(env):
    """The app's history and the "Get a file" flow rely on this: a transfer is only ever visible to its owner."""
    svc, *_ = env
    v = await start(
        svc, from_device="srv", to_device="phone", source_device_id="phone"
    )  # a "get" asked by the destination
    assert [t["id"] for t in svc.list("u1")] == [v["id"]]
    assert svc.list("u2") == []
    with pytest.raises(TransferError) as e:
        svc.get("u2", v["id"])
    assert e.value.status == 404
    with pytest.raises(TransferError) as e:
        await svc.cancel("u2", v["id"])
    assert e.value.status == 404
    assert svc.get("u1", v["id"])["status"] == "requested"  # untouched


@pytest.mark.asyncio
async def test_a_wrong_checksum_fails_the_transfer_and_deletes_the_data(env):
    svc, devs, _, _, d = env
    v = await start(svc)
    with pytest.raises(TransferError, match="checksum"):
        await upload(svc, v["id"], sha="0" * 64)
    assert svc.get("u1", v["id"])["status"] == "failed" and not list(d.glob("*.part"))
    assert all(f[1]["type"] != "transfer.download" for f in devs.sent)  # the destination was never told


@pytest.mark.asyncio
async def test_size_limits_and_overrun_are_refused(env):
    svc, *_ = env
    v = await start(svc)
    with pytest.raises(TransferError) as e:
        await svc.begin("u1", "srv", v["id"], size=10**9, sha256=SHA, filename="x")
    assert e.value.status == 413 and svc.get("u1", v["id"])["status"] == "failed"
    v2 = await start(svc)
    await svc.begin("u1", "srv", v2["id"], size=10, sha256=SHA, filename="x")
    with pytest.raises(TransferError, match="more data"):
        await svc.put_chunk("u1", "srv", v2["id"], 0, b"x" * 11)


@pytest.mark.asyncio
async def test_a_resumed_upload_must_continue_at_the_received_offset(env):
    svc, *_ = env
    v = await start(svc)
    await svc.begin("u1", "srv", v["id"], size=len(DATA), sha256=SHA, filename="m")
    await svc.put_chunk("u1", "srv", v["id"], 0, DATA[:3000])
    with pytest.raises(TransferError, match="expected offset 3000"):
        await svc.put_chunk("u1", "srv", v["id"], 5000, DATA[5000:6000])
    again = await svc.begin("u1", "srv", v["id"], size=len(DATA), sha256=SHA, filename="m")  # the device reconnects
    assert again["received"] == 3000
    await svc.put_chunk("u1", "srv", v["id"], 3000, DATA[3000:])
    assert (await svc.finish_upload("u1", "srv", v["id"]))["status"] == "ready"


@pytest.mark.asyncio
async def test_incomplete_uploads_cannot_be_finished(env):
    svc, *_ = env
    v = await start(svc)
    await svc.begin("u1", "srv", v["id"], size=len(DATA), sha256=SHA, filename="m")
    await svc.put_chunk("u1", "srv", v["id"], 0, DATA[:100])
    with pytest.raises(TransferError, match="incomplete"):
        await svc.finish_upload("u1", "srv", v["id"])


@pytest.mark.parametrize("tid", ["../../etc/passwd", "xfer_../x", "x", "xfer_ZZZZZZZZZZZZZZZZ"])
def test_a_transfer_id_can_never_be_a_path(env, tid):
    svc, *_ = env
    with pytest.raises(TransferError):
        svc._blob(tid)


# ------------------------------------------------------------------ cleanup


@pytest.mark.asyncio
async def test_failure_cancel_and_expiry_all_delete_the_relay_copy_and_tell_the_user_where_it_matters(env):
    svc, _, note, clock, d = env
    v = await start(svc)
    await upload(svc, v["id"])
    await svc.fail("u1", "phone", v["id"], "no space left on device")
    assert svc.get("u1", v["id"])["status"] == "failed" and not list(d.glob("*.part"))
    assert "no space left" in note.sent[-1][2]

    v2 = await start(svc)
    await upload(svc, v2["id"])
    await svc.cancel("u1", v2["id"])
    assert svc.get("u1", v2["id"])["status"] == "cancelled" and not list(d.glob("*.part"))

    v3 = await start(svc)
    await upload(svc, v3["id"])
    clock.now = T0 + timedelta(minutes=45)
    await svc.sweep()
    assert svc.get("u1", v3["id"])["status"] == "expired" and not list(d.glob("*.part"))


@pytest.mark.asyncio
async def test_leftover_blobs_from_before_a_restart_are_removed_at_start(env):
    svc, _, _, _, d = env
    (d / "xfer_0123456789abcdef.part").write_bytes(b"old")
    await svc.start()
    try:
        assert not list(d.glob("*.part"))
    finally:
        await svc.shutdown()


# ------------------------------------------------------------------ planner capabilities and approval


@pytest.mark.asyncio
async def test_transfer_send_by_names_and_status_in_words(env):
    svc, *_ = env
    caps = {c.id: c for c in build_transfer_capabilities(svc)}
    assert caps["transfer.send"].requires_confirmation and not caps["transfer.status"].requires_confirmation
    out = await caps["transfer.send"].handler(
        {"path": "/home/me/model.bin", "from_device": "gpu server", "to_device": "phone"},
        user_id="u1",
        task=SimpleNamespace(metadata={"source_device_id": "phone"}),
    )
    assert out["from_device"] == "srv" and out["to_device"] == "phone" and out["status"] == "requested"
    st = await caps["transfer.status"].handler({}, user_id="u1")
    assert "model.bin" in st["summary"] and "GPU server → Phone" in st["summary"]
    with pytest.raises(ValueError, match="do not know a device"):
        await caps["transfer.send"].handler({"path": "/a", "to_device": "nope"}, user_id="u1")


def test_a_remembered_approval_must_pin_the_file_and_the_destination():
    assert not binding_allowed("transfer.send", ParamBinding(mode=BindingMode.ANY))
    assert not binding_allowed("transfer.send", ParamBinding(mode=BindingMode.KEYS, keys=["path"]))
    assert binding_allowed("transfer.send", ParamBinding(mode=BindingMode.KEYS, keys=["path", "to_device"]))
    assert binding_allowed("transfer.send", ParamBinding(mode=BindingMode.EXACT))


def test_agents_never_get_transfer_tools():
    from pai.agent.tools import resolve_tool_patterns

    assert resolve_tool_patterns(["*"], ["transfer.send", "browser.open"]) == ["browser.open"]


# ------------------------------------------------------------------ the HTTP surface


def make_app(svc):
    app = FastAPI()

    @app.middleware("http")
    async def auth(request: Request, call_next):
        request.state.user_id = request.headers.get("X-User")
        return await call_next(request)

    app.include_router(routes.router, prefix="/api/v1")

    class _Devices:  # every device named in these tests belongs to user u1
        async def get(self, device_id):
            return SimpleNamespace(id=device_id, user_id="u1")

    app.state.context = SimpleNamespace(transfers=svc, orchestrator=SimpleNamespace(device_manager=_Devices()))
    return app


def H(user="u1", device=None):
    return {"X-User": user, **({"X-PAI-Device-Id": device} if device else {})}


def test_http_upload_then_ranged_download(env):
    svc, *_ = env
    loop = asyncio.new_event_loop()
    v = loop.run_until_complete(start(svc))
    with TestClient(make_app(svc)) as c:
        base = f"/api/v1/transfers/{v['id']}"
        assert (
            c.post(
                f"{base}/begin", json={"size": len(DATA), "sha256": SHA, "filename": "m.bin"}, headers=H(device="phone")
            ).status_code
            == 403
        )
        assert (
            c.post(
                f"{base}/begin", json={"size": len(DATA), "sha256": SHA, "filename": "m.bin"}, headers=H(device="srv")
            ).status_code
            == 200
        )
        assert c.put(f"{base}/chunk?offset=0", content=DATA[:5000], headers=H(device="srv")).json() == {
            "received": 5000
        }
        assert c.put(f"{base}/chunk?offset=0", content=DATA[:5000], headers=H(device="srv")).status_code == 409
        assert c.get(base, headers=H()).json()["received"] == 5000  # where the device resumes
        assert c.put(f"{base}/chunk?offset=5000", content=DATA[5000:], headers=H(device="srv")).status_code == 200
        assert c.post(f"{base}/finish", headers=H(device="srv")).json()["status"] == "ready"
        assert c.get(f"{base}/download", headers=H(device="srv")).status_code == 403
        full = c.get(f"{base}/download", headers=H(device="phone"))
        assert full.status_code == 200 and full.content == DATA
        part = c.get(f"{base}/download", headers={**H(device="phone"), "Range": "bytes=10000-"})
        assert (
            part.status_code == 206
            and part.content == DATA[10000:]
            and part.headers["content-range"] == f"bytes 10000-{len(DATA) - 1}/{len(DATA)}"
        )
        assert (
            c.post(f"{base}/complete", json={"saved_as": "/x/m.bin"}, headers=H(device="phone")).json()["status"]
            == "done"
        )
        assert c.get(base, headers=H("u2")).status_code == 404
        assert c.get("/api/v1/transfers/..%2f..%2fetc", headers=H()).status_code in (404, 422)
    loop.close()


# ------------------------------------------------------------------ time, speed and live status


@pytest.mark.asyncio
async def test_speed_eta_and_elapsed_follow_the_clock(env):
    svc, _, _, clock, _ = env
    v = await start(svc)
    await svc.begin("u1", "srv", v["id"], size=len(DATA), sha256=SHA, filename="m.bin")
    clock.now = T0 + timedelta(seconds=1)
    await svc.put_chunk("u1", "srv", v["id"], 0, DATA[:2048])  # 2 KiB in the first second
    clock.now = T0 + timedelta(seconds=2)
    await svc.put_chunk("u1", "srv", v["id"], 2048, DATA[2048:4096])
    got = svc.get("u1", v["id"])
    assert got["elapsed_seconds"] == 2.0 and got["uploaded"] == 4096 and got["downloaded"] == 0
    assert got["speed_bps"] == 2048  # 4 KiB over the last 2 s window
    assert got["percent"] == round(4096 * 100 / (2 * len(DATA)), 1)  # each leg is half the work
    assert got["eta_seconds"] == round(((len(DATA) - 4096) + len(DATA)) / 2048)
    assert "uploading from GPU server" in got["summary"] and "left" in got["summary"] and "2 s so far" in got["summary"]


@pytest.mark.asyncio
async def test_the_download_leg_reports_its_own_progress_and_the_finished_summary_says_how_long_it_took(env):
    svc, _, _, clock, _ = env
    v = await start(svc)
    await upload(svc, v["id"])
    clock.now = T0 + timedelta(seconds=3)
    svc.open_download("u1", "phone", v["id"])
    await svc.note_download(v["id"], 1024)
    clock.now = T0 + timedelta(seconds=5)
    await svc.note_download(v["id"], 6144)
    mid = svc.get("u1", v["id"])
    assert mid["status"] == "downloading" and mid["downloaded"] == 6144 and mid["percent"] > 50 and mid["speed_bps"] > 0
    assert "Phone is downloading it" in mid["summary"]
    clock.now = T0 + timedelta(seconds=10)
    done = await svc.complete("u1", "phone", v["id"], "/home/me/PAI Transfers/model.bin")
    assert (
        done["percent"] == 100.0
        and done["elapsed_seconds"] == 10.0
        and done["eta_seconds"] is None
        and done["speed_bps"] is None
    )
    assert "in 10 s" in done["summary"] and "on average" in done["summary"]


@pytest.mark.asyncio
async def test_live_progress_frames_reach_the_users_connected_devices_but_not_more_than_one_a_second(env):
    svc, devs, _, clock, _ = env
    v = await start(svc)
    devs.sent.clear()
    await svc.begin("u1", "srv", v["id"], size=len(DATA), sha256=SHA, filename="m.bin")
    progress = lambda: [f for _, f in devs.sent if f["type"] == "transfer.progress"]
    first = len(progress())
    assert first >= 1 and progress()[-1]["transfer"]["id"] == v["id"]
    for i in range(3):  # three chunks in the same second: one frame at most
        await svc.put_chunk("u1", "srv", v["id"], i * 100, DATA[i * 100 : (i + 1) * 100])
    assert len(progress()) <= first + 1
    clock.now = T0 + timedelta(seconds=1.5)
    await svc.put_chunk("u1", "srv", v["id"], 300, DATA[300:400])
    n = len(progress())
    assert progress()[-1]["transfer"]["uploaded"] == 400
    await svc.put_chunk("u1", "srv", v["id"], 400, DATA[400:500])
    assert len(progress()) == n  # throttled again
    await svc.fail("u1", "srv", v["id"], "disk error")  # a status change is never throttled
    assert progress()[-1]["transfer"]["status"] == "failed"
    reached = {d for d, f in devs.sent if f["type"] == "transfer.progress"}
    assert reached == {"srv", "phone", "locked"}  # all of the user's connected devices
    assert "theirs" not in reached  # never another user's


def test_http_download_reports_progress_to_the_service(env):
    svc, *_ = env
    loop = asyncio.new_event_loop()
    v = loop.run_until_complete(start(svc))
    loop.run_until_complete(upload(svc, v["id"]))
    with TestClient(make_app(svc)) as c:
        assert c.get(f"/api/v1/transfers/{v['id']}/download", headers=H(device="phone")).content == DATA
        got = c.get(f"/api/v1/transfers/{v['id']}", headers=H()).json()
        assert got["downloaded"] == len(DATA) and "percent" in got and "elapsed_seconds" in got
    loop.close()


def test_http_manual_send_from_this_device(env):
    """The app's "Send a file": POST /transfers from the sending device, no approval step."""
    svc, devs, *_ = env
    with TestClient(make_app(svc)) as c:
        r = c.post(
            "/api/v1/transfers", json={"to_device": "phone", "path": "/home/me/model.bin"}, headers=H(device="srv")
        )
        assert r.status_code == 200, r.text
        v = r.json()
        assert (v["from_device"], v["to_device"], v["status"]) == ("srv", "phone", "requested")
        assert devs.sent[-1][0] == "srv" and devs.sent[-1][1]["type"] == "transfer.upload"
        # no sending device known
        assert c.post("/api/v1/transfers", json={"to_device": "phone", "path": "/x"}, headers=H()).status_code == 400
        # same device, someone else's device, offline destination, bad path
        assert (
            c.post("/api/v1/transfers", json={"to_device": "srv", "path": "/x"}, headers=H(device="srv")).status_code
            == 400
        )
        assert c.post(
            "/api/v1/transfers", json={"to_device": "theirs", "path": "/x"}, headers=H(device="srv")
        ).status_code in (403, 404)
        devs.online["phone"] = False
        assert (
            c.post("/api/v1/transfers", json={"to_device": "phone", "path": "/y"}, headers=H(device="srv")).status_code
            == 409
        )
        assert (
            c.post(
                "/api/v1/transfers", json={"to_device": "phone", "path": "../etc"}, headers=H(device="srv")
            ).status_code
            == 400
        )


# ------------------------------------------------------------------ the Files plugin is needed on both devices
@pytest.mark.asyncio
async def test_both_devices_need_the_files_plugin_before_a_transfer_starts(env, tmp_path):
    _, devs, note, clock, _ = env
    have = {"srv": False, "phone": True}

    async def has(device_id):
        return have[device_id]

    svc = TransferService(
        directory=tmp_path / "xfer", devices=devs, notifier=note, clock=clock, max_bytes=50_000, has_files_plugin=has
    )
    with pytest.raises(TransferError) as e:
        await start(svc)
    assert "Files plugin" in str(e.value) and e.value.status == 409 and not devs.sent
    have.update(srv=True, phone=False)
    with pytest.raises(TransferError) as e:
        await start(svc)
    assert "Files plugin" in str(e.value) and not devs.sent
    have["phone"] = True
    assert (await start(svc))["status"] == "requested"


# ------------------------------------------------------------------ one trace per transfer


@pytest.fixture
def traces():
    from pai.observability.store import TraceStore
    from pai.observability.tracer import Tracer, get_tracer, set_tracer

    before, store = get_tracer(), TraceStore(persist_dir=None)
    set_tracer(Tracer(store))
    yield store
    set_tracer(before)


@pytest.mark.asyncio
async def test_a_transfer_is_one_trace_across_all_its_requests(env, traces):
    svc, _devs, _note, _, _d = env
    v = await start(svc)
    await upload(svc, v["id"])
    await svc.complete("u1", "phone", v["id"], "/home/me/x")
    ev = traces.get_trace(f"transfer_{v['id']}")
    assert (ev[0].kind, ev[0].name) == ("trace.start", "transfer.run")
    assert ev[0].attributes["from_device_id"] == "srv" and ev[0].attributes["route"] == "device_to_device"
    spans = [e.name for e in ev if e.kind == "span.end"]
    assert spans == ["transfer.begin", "transfer.finish_upload", "transfer.complete"]  # chunks are counted, not spans
    end = ev[-1]
    assert (
        end.kind == "trace.end"
        and end.attributes["status"] == "completed"
        and end.attributes["transfer_status"] == "done"
    )
    assert end.attributes["chunk_count"] == 1 and end.attributes["received_bytes"] == len(DATA)
    assert "/home/me" not in repr([e.attributes for e in ev])  # no paths in the trace


@pytest.mark.asyncio
async def test_a_checksum_failure_ends_the_trace_failed_with_the_reason(env, traces):
    svc, *_ = env
    v = await start(svc)
    with pytest.raises(TransferError):
        await upload(svc, v["id"], sha="0" * 64)
    s = traces.get_summary(f"transfer_{v['id']}")
    assert s.status == "failed" and s.error_count >= 1


@pytest.mark.asyncio
async def test_a_cancelled_transfer_ends_the_trace_cancelled(env, traces):
    svc, *_ = env
    v = await start(svc)
    await svc.cancel("u1", v["id"])
    assert traces.get_summary(f"transfer_{v['id']}").status == "cancelled"


# ------------------------------------------------------------------ folder names (PAI-PLG-015, step 8)


def _placer(roots=("/storage/emulated/0/Download",), folders=None):
    """A placer built on the real resolver: what SecurityManager.place_device_path does with a device's facts."""
    from pai.files import resolve_path
    from pai.security.scopes.filesystem import known_folders_from

    known = known_folders_from(folders if folders is not None else {"downloads": "/storage/emulated/0/Download"})

    async def place(device_id, text):
        return resolve_path(text, folders=known, allowed_roots=list(roots), device_home=None)

    return place


def _with_placer(tmp_path, placer):
    devs = Devices()
    (tmp_path / "x").mkdir()
    svc = TransferService(directory=tmp_path / "x", devices=devs, clock=Clock(), max_bytes=50_000, path_placer=placer)
    return svc, devs


@pytest.mark.asyncio
async def test_a_folder_name_in_the_source_path_is_placed_on_the_source_device(tmp_path):
    svc, devs = _with_placer(tmp_path, _placer())
    await start(svc, from_device="phone", to_device="srv", path="Downloads/report.pdf", source_device_id="srv")
    assert devs.sent[0][0] == "phone"
    assert devs.sent[0][1]["path"] == "/storage/emulated/0/Download/report.pdf"


@pytest.mark.asyncio
async def test_a_source_name_that_cannot_be_placed_is_refused_with_the_plain_message(tmp_path):
    svc, devs = _with_placer(tmp_path, _placer(roots=("/data/pai", "/tmp/pai"), folders={}))
    with pytest.raises(TransferError, match="relative path"):
        await start(svc, path="report.pdf")
    assert devs.sent == []


@pytest.mark.asyncio
async def test_tilde_and_absolute_source_paths_are_not_disturbed(tmp_path):
    svc, devs = _with_placer(tmp_path, _placer())
    await start(svc, path="~/a.txt")
    await start(svc, path="/home/me/b.txt", from_device="phone", to_device="srv", source_device_id="srv")
    assert [f["path"] for _, f in devs.sent] == ["~/a.txt", "/home/me/b.txt"]


@pytest.mark.asyncio
async def test_a_destination_folder_name_is_placed_on_the_destination_device(tmp_path):
    svc, _ = _with_placer(tmp_path, _placer())
    v = await start(svc, from_device="srv", to_device="phone", dest_path="Downloads", source_device_id="srv")
    assert svc._t[v["id"]]["dest_path"] == "/storage/emulated/0/Download"


@pytest.mark.asyncio
async def test_a_destination_that_cannot_be_placed_stays_as_written_for_the_device(tmp_path):
    svc, _ = _with_placer(tmp_path, _placer(roots=("/data/pai", "/tmp/pai"), folders={}))
    v = await start(svc, from_device="srv", to_device="phone", dest_path="PAI Transfers/x", source_device_id="srv")
    assert svc._t[v["id"]]["dest_path"] == "PAI Transfers/x"


@pytest.mark.asyncio
async def test_a_problem_never_describes_a_device_the_user_does_not_own(tmp_path):
    seen = []

    async def spy(device_id, text):
        seen.append(device_id)
        return _placer()(device_id, text)

    svc, _ = _with_placer(tmp_path, spy)
    with pytest.raises(TransferError):
        await start(svc, from_device="theirs", path="Downloads/x")
    assert seen == []  # ownership was checked first: the foreign device's folders were never read


# ------------------------------------------------------------------ pause and resume


@pytest.mark.asyncio
async def test_pausing_an_upload_tells_both_devices_refuses_chunks_and_resume_continues_from_the_offset(env):
    svc, devs, *_ = env
    v = await start(svc)
    tid = v["id"]
    await svc.begin("u1", "srv", tid, size=len(DATA), sha256=SHA, filename="model.bin")
    await svc.put_chunk("u1", "srv", tid, 0, DATA[:4000])
    paused = await svc.pause("u1", tid)
    assert paused["status"] == "paused" and paused["received"] == 4000 and "paused at" in paused["summary"]
    assert {d for d, f in devs.sent if f["type"] == "transfer.pause"} == {"srv", "phone"}
    with pytest.raises(TransferError) as err:
        await svc.put_chunk("u1", "srv", tid, 4000, DATA[4000:])
    assert err.value.status == 409
    assert (await svc.pause("u1", tid))["status"] == "paused"  # pausing twice is harmless
    devs.sent.clear()
    resumed = await svc.resume("u1", tid)
    assert resumed["status"] == "uploading"
    asked = [(d, f) for d, f in devs.sent if f["type"] != "transfer.progress"]
    assert asked == [("srv", {"type": "transfer.upload", "transfer_id": tid, "path": v["path"], "max_bytes": 50_000})]
    assert any(f["type"] == "transfer.progress" and f["transfer"]["status"] == "uploading" for _, f in devs.sent)
    info = await svc.begin("u1", "srv", tid, size=len(DATA), sha256=SHA, filename="model.bin")
    assert info["received"] == 4000  # the device resumes where the server got to
    await svc.put_chunk("u1", "srv", tid, 4000, DATA[4000:])
    assert (await svc.finish_upload("u1", "srv", tid))["status"] == "ready"


@pytest.mark.asyncio
async def test_a_paused_download_is_refused_and_resume_sends_the_download_again(env):
    svc, devs, *_ = env
    v = await start(svc)
    tid = v["id"]
    await svc.begin("u1", "srv", tid, size=len(DATA), sha256=SHA, filename="model.bin")
    await svc.put_chunk("u1", "srv", tid, 0, DATA)
    await svc.finish_upload("u1", "srv", tid)
    svc.open_download("u1", "phone", tid)
    await svc.pause("u1", tid)
    assert svc.is_paused(tid)
    with pytest.raises(TransferError):
        svc.open_download("u1", "phone", tid)
    devs.sent.clear()
    assert (await svc.resume("u1", tid))["status"] == "ready"
    did, frame = next((d, f) for d, f in devs.sent if f["type"] == "transfer.download")
    assert did == "phone" and frame["sha256"] == SHA
    path, _ = svc.open_download("u1", "phone", tid)
    assert path.read_bytes() == DATA


@pytest.mark.asyncio
async def test_pausing_is_refused_up_front_when_the_sending_device_is_too_old_to_know_the_pause_frame(env):
    """An older app or pai-device does not list "transfer.pause" and would fail the transfer on the server's 409,
    so the pause is refused with a plain reason and the transfer keeps moving (ISS-0373)."""
    svc, devs, *_ = env
    devs.table["srv"].metadata = {}
    v = await start(svc)
    tid = v["id"]
    await svc.begin("u1", "srv", tid, size=len(DATA), sha256=SHA, filename="model.bin")
    devs.sent.clear()
    with pytest.raises(TransferError) as err:
        await svc.pause("u1", tid)
    assert err.value.status == 409 and str(err.value) == "GPU server needs an update to pause transfers"
    assert svc.get("u1", tid)["status"] == "uploading"
    assert not [f for _, f in devs.sent if f["type"] == "transfer.pause"]
    await svc.put_chunk("u1", "srv", tid, 0, DATA)  # still moving


@pytest.mark.asyncio
async def test_the_pause_check_looks_at_the_device_moving_the_bytes_now(env):
    """While downloading, the destination is the one that would see the 409; an old source no longer matters."""
    svc, devs, *_ = env
    v = await start(svc)
    tid = v["id"]
    await svc.begin("u1", "srv", tid, size=len(DATA), sha256=SHA, filename="model.bin")
    await svc.put_chunk("u1", "srv", tid, 0, DATA)
    await svc.finish_upload("u1", "srv", tid)
    devs.table["srv"].metadata = {"features": []}
    devs.table["phone"].metadata = {"features": ["something.else"]}
    with pytest.raises(TransferError, match="Phone needs an update to pause transfers"):
        await svc.pause("u1", tid)
    devs.table["phone"].metadata = {"features": ["transfer.pause"]}
    assert (await svc.pause("u1", tid))["status"] == "paused"


@pytest.mark.asyncio
async def test_a_download_that_finished_as_it_was_paused_still_completes(env):
    svc, *_ = env
    v = await start(svc)
    tid = v["id"]
    await svc.begin("u1", "srv", tid, size=len(DATA), sha256=SHA, filename="model.bin")
    await svc.put_chunk("u1", "srv", tid, 0, DATA)
    await svc.finish_upload("u1", "srv", tid)
    svc.open_download("u1", "phone", tid)
    await svc.pause("u1", tid)
    assert (await svc.complete("u1", "phone", tid, "/x/model.bin"))["status"] == "done"


@pytest.mark.asyncio
async def test_resume_needs_the_device_of_the_current_leg_online_and_stays_paused_otherwise(env):
    svc, devs, *_ = env
    v = await start(svc)
    await svc.pause("u1", v["id"])
    devs.online["srv"] = False
    with pytest.raises(TransferError) as err:
        await svc.resume("u1", v["id"])
    assert err.value.status == 409 and "offline" in str(err.value)
    assert svc.get("u1", v["id"])["status"] == "paused"


@pytest.mark.asyncio
async def test_only_the_owner_pauses_and_a_finished_transfer_cannot_be_paused(env):
    svc, *_ = env
    v = await start(svc)
    with pytest.raises(TransferError) as err:
        await svc.pause("u2", v["id"])
    assert err.value.status == 404
    await svc.cancel("u1", v["id"])
    with pytest.raises(TransferError):
        await svc.pause("u1", v["id"])
    with pytest.raises(TransferError):
        await svc.resume("u1", v["id"])


@pytest.mark.asyncio
async def test_a_paused_transfer_can_be_cancelled_and_counts_as_in_flight(env):
    svc, _, _, _, d = env
    v = await start(svc)
    await svc.begin("u1", "srv", v["id"], size=len(DATA), sha256=SHA, filename="model.bin")
    await svc.put_chunk("u1", "srv", v["id"], 0, DATA[:100])
    await svc.pause("u1", v["id"])
    assert (await svc.cancel("u1", v["id"]))["status"] == "cancelled"
    assert not (d / f"{v['id']}.part").exists()


@pytest.mark.asyncio
async def test_paused_transfers_are_not_failed_as_idle_but_expire_after_the_paused_limit(env):
    svc, _, _, clock, _ = env
    v = await start(svc)
    await svc.pause("u1", v["id"])
    clock.now += timedelta(minutes=30)  # longer than the idle limit
    await svc.sweep()
    assert svc.get("u1", v["id"])["status"] == "paused"
    clock.now += PAUSED_TTL
    await svc.sweep()
    got = svc.get("u1", v["id"])
    assert got["status"] == "expired" and "paused for too long" in got["error"]


def test_http_pause_and_resume_are_owner_only_and_stop_the_download_stream(env):
    svc, *_ = env
    loop = asyncio.new_event_loop()
    v = loop.run_until_complete(start(svc))
    base = f"/api/v1/transfers/{v['id']}"
    with TestClient(make_app(svc)) as c:
        assert c.post(f"{base}/pause", headers=H("u2")).status_code == 404
        assert c.post(f"{base}/pause", headers=H()).json()["status"] == "paused"
        assert c.post(f"{base}/resume", headers=H()).json()["status"] == "requested"
        c.post(f"{base}/begin", json={"size": len(DATA), "sha256": SHA, "filename": "m.bin"}, headers=H(device="srv"))
        c.put(f"{base}/chunk?offset=0", content=DATA, headers=H(device="srv"))
        c.post(f"{base}/finish", headers=H(device="srv"))
        c.post(f"{base}/pause", headers=H())
        assert c.get(f"{base}/download", headers=H(device="phone")).status_code == 409
    loop.close()
