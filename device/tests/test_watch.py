"""Watches on this device: the log/process checks, folder rules, and the runner that reports to the backend."""
import asyncio
import os
import time

import pytest

from pai_device.watch import WatchRunner, WatchState, evaluate, validate_spec
from pai_device.watch.checks import ProcessLister, SpecError
from pai_device.watch.policy import path_refusal

NOW = 1_700_000_000.0


def fake_proc(root, pid, comm, cmdline, *, state="S", started_ticks=1000, utime=50, stime=50, rss_pages=2560):
    d = root / str(pid)
    d.mkdir(parents=True)
    (d / "comm").write_text(comm + "\n")
    (d / "cmdline").write_bytes(cmdline.replace(" ", "\x00").encode())
    # after "(comm) ": state ppid pgrp session tty tpgid flags minflt cminflt majflt cmajflt utime stime ... starttime(idx 19)
    rest = [state] + ["0"] * 10 + [str(utime), str(stime)] + ["0"] * 6 + [str(started_ticks)] + ["0"] * 5
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(rest))
    (d / "statm").write_text(f"10000 {rss_pages} 0 0 0 0 0")


@pytest.fixture
def procroot(tmp_path):
    root = tmp_path / "proc"
    root.mkdir()
    (root / "stat").write_text("cpu 0 0 0\nbtime 1699990000\n")
    return root


def spec(log=None, proc=None, **kw):
    s = {"interval_seconds": 30}
    if log:
        s["log"] = log
    if proc:
        s["process"] = proc
    s.update(kw)
    return validate_spec(s)


def run(c, st, procs=None, now=NOW, refuse=None):
    return evaluate(c, st, now=now, procs=procs, path_refusal=refuse or (lambda p: None))


# ----------------------------------------------------------------- spec validation

@pytest.mark.parametrize("bad", [
    {"interval_seconds": 1, "process": {"pid": 1}},
    {"interval_seconds": 30},
    {"log": {"path": "/a/../b", "error_patterns": []}},
    {"log": {"path": "/a.log", "error_patterns": ["(a+)+$"]}},
    {"log": {"path": "/a.log", "progress_pattern": r"\d+"}},
    {"process": {}},
])
def test_a_bad_spec_from_the_backend_is_refused(bad):
    with pytest.raises(SpecError):
        validate_spec(bad)


# ----------------------------------------------------------------- the log

def test_history_in_the_log_is_not_an_alarm_but_new_errors_are(tmp_path):
    log = tmp_path / "train.log"
    log.write_text("old Traceback (most recent call last)\nstep 5/100 loss=2.5\n")
    c, st = spec(log={"path": str(log), "error_patterns": ["Traceback"],
                      "progress_pattern": r"step (?P<step>\d+)/(?P<total>\d+) loss=(?P<loss>[\d.]+)"}), WatchState()
    r1 = run(c, st)
    assert r1["condition"] == "ok" and r1["progress"] == {"step": "5", "total": "100", "loss": "2.5"}   # status works at once
    with open(log, "a") as f:
        f.write("step 6/100 loss=2.4\n")
    r2 = run(c, st)
    assert r2["condition"] == "ok" and r2["progress"]["step"] == "6"
    with open(log, "a") as f:
        f.write("Traceback (most recent call last)\n  RuntimeError: boom\n")
    r3 = run(c, st)
    assert r3["condition"] == "error" and r3["matched"].startswith("Traceback")
    assert run(c, st) is r3                                              # terminal: the same report is repeated


def test_a_done_pattern_finishes_the_watch(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("")
    c, st = spec(log={"path": str(log), "done_patterns": ["Training complete"], "error_patterns": ["Traceback"]}), WatchState()
    run(c, st)
    log.write_text("epoch 3\nTraining complete\n")
    r = run(c, st)
    assert r["condition"] == "finished" and "Training complete" in r["matched"]


def test_progress_bars_that_redraw_with_carriage_returns_are_read(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("")
    c, st = spec(log={"path": str(log), "progress_pattern": r"(?P<pct>\d+)%", "error_patterns": ["zzz"]}), WatchState()
    run(c, st)
    with open(log, "a") as f:
        f.write("10%\r20%\r30%\r")
    assert run(c, st)["progress"] == {"pct": "30"}


def test_a_rotated_log_is_read_from_the_start_again(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("x" * 5000 + "\n")
    c, st = spec(log={"path": str(log), "error_patterns": ["FATAL"]}), WatchState()
    run(c, st)
    log.write_text("FATAL boom\n")                                       # truncated, shorter than where we were
    assert run(c, st)["condition"] == "error"


def test_a_silent_log_is_stalled_and_the_report_says_how_long(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("hello\n")
    os.utime(log, (NOW - 1000, NOW - 1000))
    c, st = spec(log={"path": str(log), "error_patterns": ["zzz"], "stall_seconds": 600}), WatchState()
    r = run(c, st)
    assert r["condition"] == "stalled" and r["log"]["idle_seconds"] == 1000


def test_a_missing_log_is_patient_with_a_process_and_an_error_without_one(tmp_path):
    only_log, st = spec(log={"path": str(tmp_path / "nope.log"), "error_patterns": ["zzz"]}), WatchState()
    for _ in range(4):
        assert run(only_log, st)["condition"] == "ok"
    assert run(only_log, st)["condition"] == "error"


def test_huge_log_chunks_are_bounded(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("")
    c, st = spec(log={"path": str(log), "error_patterns": ["NEVER"]}), WatchState()
    run(c, st)
    with open(log, "a") as f:
        f.write(("line " * 30 + "\n") * 20000)                           # ~3 MB appended between two checks
    t0 = time.time()
    assert run(c, st)["condition"] == "ok" and time.time() - t0 < 2


# ----------------------------------------------------------------- folder rules

def test_secret_and_system_folders_cannot_be_watched(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert "secrets" in path_refusal(str(tmp_path / ".ssh" / "log"))
    assert "not allowed" in path_refusal("/etc/shadow")
    assert path_refusal(str(tmp_path / "runs" / "train.log")) is None
    assert "not in the default" in path_refusal("/opt/other/x.log")


def test_the_files_plugin_folder_rules_win_when_the_user_set_them(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    allowed = tmp_path / "ok"
    allowed.mkdir()
    values = {"allowedPaths": [str(allowed)], "deniedPaths": [], "readOnly": False}
    assert path_refusal(str(allowed / "a.log"), values) is None
    assert path_refusal(str(tmp_path / "other" / "a.log"), values) is not None


def test_a_refused_path_is_reported_as_an_error_not_silence(tmp_path):
    c, st = spec(log={"path": "/etc/passwd", "error_patterns": ["x"]}), WatchState()
    r = evaluate(c, st, now=NOW, path_refusal=lambda p: "not allowed here")
    assert r["condition"] == "error" and "not allowed here" in r["detail"]


# ----------------------------------------------------------------- processes

def test_a_running_process_is_found_by_command_line_and_reports_stats(procroot):
    fake_proc(procroot, 4242, "python3", "python3 train.py --lr 0.1", started_ticks=100_000)
    c, st = spec(proc={"cmdline_contains": "train.py"}), WatchState()
    r = run(c, st, ProcessLister(str(procroot)))
    assert r["condition"] == "ok" and r["process"]["running"] and r["process"]["pid"] == 4242
    assert r["process"]["name"] == "python3" and r["process"]["rss_mb"] == 10.0
    assert "cmdline" not in str(r)                                       # the command line never leaves the device


def test_process_exit_means_finished_and_it_stays_finished(procroot):
    fake_proc(procroot, 4242, "python3", "python3 train.py")
    c, st = spec(proc={"name": "python3"}), WatchState()
    pl = ProcessLister(str(procroot))
    assert run(c, st, pl)["condition"] == "ok"
    import shutil
    shutil.rmtree(procroot / "4242")
    r = run(c, st, pl)
    assert r["condition"] == "finished" and r["detail"] == "the process exited"
    assert run(c, st, pl) is r


def test_a_zombie_counts_as_gone(procroot):
    fake_proc(procroot, 9, "python3", "python3 train.py", state="Z")
    c, st = spec(proc={"pid": 9}), WatchState()
    assert run(c, st, ProcessLister(str(procroot)))["condition"] == "not_found"


def test_a_process_that_never_shows_up_is_an_error_after_a_few_checks(procroot):
    c, st = spec(proc={"name": "ghost"}), WatchState()
    pl = ProcessLister(str(procroot))
    assert [run(c, st, pl)["condition"] for _ in range(3)] == ["not_found", "not_found", "error"]


def test_an_error_line_beats_the_process_exiting(procroot, tmp_path):
    fake_proc(procroot, 7, "python3", "python3 train.py")
    log = tmp_path / "t.log"
    log.write_text("")
    c, st = spec(proc={"pid": 7}, log={"path": str(log), "error_patterns": ["CUDA out of memory"]}), WatchState()
    pl = ProcessLister(str(procroot))
    run(c, st, pl)
    import shutil
    shutil.rmtree(procroot / "7")
    log.write_text("RuntimeError: CUDA out of memory\n")
    r = run(c, st, pl)
    assert r["condition"] == "error" and "CUDA" in r["matched"]


# ----------------------------------------------------------------- the runner

@pytest.mark.asyncio
async def test_runner_reports_applies_the_list_and_drops_removed_watches(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("")
    sent = []

    async def send(frame):
        sent.append(frame)

    async def sleep(_):
        await asyncio.sleep(3600)                                         # one check per start in this test

    r = WatchRunner(send, lambda p: None, sleep=sleep, clock=lambda: NOW)
    w = {"id": "w1", "spec": {"interval_seconds": 30, "log": {"path": str(log), "error_patterns": ["BOOM"]}}}
    r.set_watches([w])
    for _ in range(50):
        if sent:
            break
        await asyncio.sleep(0.01)
    assert sent[0]["type"] == "event" and sent[0]["event"] == "watch.report" and sent[0]["watch_id"] == "w1"
    assert sent[0]["condition"] == "ok" and r.ids() == ["w1"]
    r.set_watches([])                                                     # the backend removed it
    assert r.ids() == []
    await r.shutdown()


@pytest.mark.asyncio
async def test_runner_tells_the_backend_when_it_refuses_a_spec():
    sent = []

    async def send(frame):
        sent.append(frame)

    r = WatchRunner(send, lambda p: None)
    r.set_watches([{"id": "bad", "spec": {"interval_seconds": 1, "process": {"pid": 1}}}])
    await asyncio.sleep(0.05)
    assert r.ids() == [] and sent[0]["condition"] == "error" and "refused" in sent[0]["detail"]


@pytest.mark.asyncio
async def test_a_terminal_report_is_repeated_when_the_first_send_was_lost(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("")
    delivered, fail = [], {"on": False}

    async def send(frame):
        if fail["on"]:
            raise ConnectionError("offline")
        delivered.append(frame)

    r = WatchRunner(send, lambda p: None, clock=lambda: NOW)
    r.set_watches([{"id": "w", "spec": {"interval_seconds": 30, "log": {"path": str(log), "error_patterns": ["BOOM"]}}}])
    await asyncio.sleep(0.05)                                             # first (ok) report goes out
    fail["on"] = True
    log.write_text("BOOM\n")
    await r.check_once("w")                                               # terminal, but the socket is down
    fail["on"] = False
    await r.check_once("w")                                               # next interval: delivered
    assert delivered[-1]["condition"] == "error" and delivered[-1]["matched"] == "BOOM"
    await r.shutdown()
