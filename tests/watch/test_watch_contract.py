"""The backend and the device validate a watch separately (the device imports nothing from `pai`).
These tests run both against the same inputs so the two can never drift apart."""

import asyncio
from types import SimpleNamespace

import pytest

pai_device = pytest.importorskip("pai_device")
from pai.watch.models import LogTarget, ProcessTarget, WatchSpec
from pai.watch.service import MemoryWatchStore, WatchService
from pai_device.watch import WatchRunner
from pai_device.watch import validate_spec as device_validate
from pai_device.watch.checks import SpecError

GOOD = [
    WatchSpec(process=ProcessTarget(pid=12)),
    WatchSpec(process=ProcessTarget(name="python3", cmdline_contains="train.py"), interval_seconds=60),
    WatchSpec(
        log=LogTarget(path="~/runs/a.log", done_patterns=["done"], progress_pattern=r"(?P<step>\d+)", stall_seconds=600)
    ),
]


@pytest.mark.parametrize("spec", GOOD)
def test_everything_the_backend_accepts_the_device_accepts(spec):
    device_validate(spec.model_dump(mode="json"))


@pytest.mark.parametrize("bad", ["(a+)+$", "(.*)*x", "([a-z]+)*", "(", "x" * 201])
def test_both_sides_refuse_the_same_dangerous_patterns(bad):
    with pytest.raises(ValueError):
        LogTarget(path="/a.log", error_patterns=[bad])
    with pytest.raises(SpecError):
        device_validate({"log": {"path": "/a.log", "error_patterns": [bad]}})


def test_default_error_patterns_added_by_the_backend_are_valid_on_the_device():
    spec = WatchSpec(log=LogTarget(path="/a.log"))
    assert spec.log.error_patterns
    assert device_validate(spec.model_dump(mode="json")).error


@pytest.mark.asyncio
async def test_a_real_round_trip_from_a_log_line_to_a_notification(tmp_path):
    """backend create -> watch.set frame -> device runner -> watch.report event -> backend -> push."""
    log = tmp_path / "train.log"
    log.write_text("")
    notes, reports = [], []

    class Devices:
        table = {"srv": SimpleNamespace(id="srv", name="srv", type="server", user_id="u1", allow_remote_invoke=True)}
        runner = None

        async def get(self, i):
            return self.table.get(i)

        async def is_connected(self, i):
            return True

        async def list_devices(self, u):
            return list(self.table.values())

        async def send(self, did, frame):  # the backend -> device frame, as JSON on the wire
            self.runner.set_watches(frame["watches"])

    class Notifier:
        async def notify(self, user_id, title, body, data):
            notes.append((title, body))

    devs = Devices()
    svc = WatchService(store=MemoryWatchStore(), devices=devs, notifier=Notifier())

    async def device_send(frame):  # the device -> backend event frame
        reports.append(frame)
        await svc.on_report("srv", {k: v for k, v in frame.items() if k not in ("type",)})

    async def sleep(_):
        await asyncio.sleep(3600)

    devs.runner = WatchRunner(device_send, lambda p: None, sleep=sleep)
    view = await svc.create(
        "u1",
        device_id="srv",
        name="LLM training",
        spec=WatchSpec(
            log=LogTarget(path=str(log), progress_pattern=r"step (?P<step>\d+)", error_patterns=["CUDA out of memory"])
        ),
    )
    for _ in range(100):
        if reports:
            break
        await asyncio.sleep(0.01)
    assert svc.get("u1", view["id"])["status"] == "active"

    log.write_text("step 41\nRuntimeError: CUDA out of memory\n")
    await devs.runner.check_once(view["id"])

    got = svc.get("u1", view["id"])
    assert got["status"] == "error" and notes and "failed" in notes[0][0] and "CUDA out of memory" in notes[0][1]
    assert devs.runner.ids() == []  # the backend took the watch off the device
    await devs.runner.shutdown()


def test_the_failure_context_spec_means_the_same_on_both_sides():
    on = WatchSpec(log=LogTarget(path="/a.log"), context_on_failure=True, context_lines=7)
    assert device_validate(on.model_dump(mode="json")).context_lines == 7
    assert device_validate(WatchSpec(log=LogTarget(path="/a.log")).model_dump(mode="json")).context_lines == 0
    for n in (1, 50):
        assert (
            device_validate(
                WatchSpec(log=LogTarget(path="/a.log"), context_on_failure=True, context_lines=n).model_dump(
                    mode="json"
                )
            ).context_lines
            == n
        )


@pytest.mark.asyncio
async def test_the_failure_context_goes_from_the_log_file_to_the_owner_redacted(tmp_path):
    """user switch -> watch.set (with the flag) -> device captures + redacts -> final report -> stored for the owner only."""
    log = tmp_path / "train.log"
    log.write_text("")
    notes = []

    class Devices:
        table = {"srv": SimpleNamespace(id="srv", name="srv", type="server", user_id="u1", allow_remote_invoke=True)}
        runner = None

        async def get(self, i):
            return self.table.get(i)

        async def is_connected(self, i):
            return True

        async def list_devices(self, u):
            return list(self.table.values())

        async def send(self, did, frame):
            self.runner.set_watches(frame["watches"])

    class Notifier:
        async def notify(self, user_id, title, body, data):
            notes.append((title, body))

    devs = Devices()
    svc = WatchService(store=MemoryWatchStore(), devices=devs, notifier=Notifier())

    async def device_send(frame):
        await svc.on_report("srv", {k: v for k, v in frame.items() if k != "type"})

    async def sleep(_):
        await asyncio.sleep(3600)

    devs.runner = WatchRunner(
        device_send,
        lambda p: None,
        sleep=sleep,
        clock=lambda: 1.0,
        device_patterns=lambda: [r"ACME-\d+"],
        context_refusal=lambda p: None,
    )
    view = await svc.create(
        "u1",
        device_id="srv",
        name="train",
        spec=WatchSpec(log=LogTarget(path=str(log), error_patterns=["CUDA out of memory"])),
    )
    await asyncio.sleep(0.05)
    await svc.set_failure_context("u1", view["id"], enabled=True, lines=4)  # the owner's tap
    await asyncio.sleep(0.05)
    log.write_text("step 41\napi_key=sk-abcdefghijklmnopqrstuvwxyz\nACME-1234 job\nRuntimeError: CUDA out of memory\n")
    await devs.runner.check_once(view["id"])

    got = svc.failure_context("u1", view["id"])
    assert got["lines"][-1] == "RuntimeError: CUDA out of memory" and len(got["lines"]) <= 4
    assert "sk-abcdef" not in repr(got) and "ACME-1234" not in repr(got)
    assert "step 41" not in repr(notes)  # a push carries only the matched line
    await devs.runner.shutdown()
