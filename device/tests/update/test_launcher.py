"""The launcher runs real child processes: restart on exit code 75, roll back a crash-looping update, forward SIGTERM."""

import os
import signal
import subprocess
import sys
import textwrap
import time
from datetime import timedelta
from pathlib import Path

from pai_update.installers import SlotInstaller
from pai_update.launcher import Launcher
from pai_update.manager import EX_RESTART
from pai_update.settings import UpdateSettings
from pai_update.state import PendingConfirm, StateStore, utcnow


def make_slot(inst: SlotInstaller, version: str, script: str) -> None:
    d = inst.slot_path(version)
    d.mkdir(parents=True)
    (d / "run.py").write_text(textwrap.dedent(script))


def log_line(version: str, log: Path) -> str:
    return f"open({str(log)!r}, 'a').write({version!r} + '\\n')\n"


def test_a_crash_looping_update_is_rolled_back_before_it_can_loop_forever(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app")
    log = tmp_path / "boots.log"
    make_slot(inst, "1.0.0", log_line("1.0.0", log) + "raise SystemExit(0)\n")
    make_slot(inst, "1.1.0", log_line("1.1.0", log) + "raise SystemExit(1)\n")  # dies at once, every time
    inst.adopt("1.1.0")
    state = StateStore(tmp_path / "root" / "update-state.json")
    with state.transaction() as s:
        s.component("app").installed = "1.0.0"
        s.component("app").pending = PendingConfirm(
            version="1.1.0", previous="1.0.0", activated_at=utcnow(), deadline=utcnow() + timedelta(minutes=5)
        )
    code = Launcher(
        installer=inst,
        component_id="app",
        command=[sys.executable, "{current}/run.py"],
        state_path=state.path,
        settings=UpdateSettings(max_boot_attempts=2),
        stable_seconds=60,
        backoff=(0.01,),
    ).run()
    assert code == 0
    assert log.read_text().split() == ["1.1.0", "1.1.0", "1.0.0"]  # two tries of the new version, then the old
    st = state.read().components["app"]
    assert (st.installed, st.pending) == ("1.0.0", None) and "1.1.0" in st.bad
    assert os.readlink(inst.current).endswith("1.0.0")


def test_exit_code_75_starts_the_new_current_version(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app")
    log = tmp_path / "boots.log"
    # 1.0.0 "installs" 1.1.0 by flipping the symlink (what SlotInstaller.activate does), then asks for a restart
    make_slot(
        inst,
        "1.0.0",
        log_line("1.0.0", log)
        + textwrap.dedent(f"""
        import os
        os.symlink('slots/1.1.0', {str(inst.base / "current.new")!r})
        os.replace({str(inst.base / "current.new")!r}, {str(inst.current)!r})
        raise SystemExit({EX_RESTART})
    """),
    )
    make_slot(inst, "1.1.0", log_line("1.1.0", log) + "raise SystemExit(0)\n")
    inst.adopt("1.0.0")
    code = Launcher(
        installer=inst,
        component_id="app",
        command=[sys.executable, "{current}/run.py"],
        state_path=tmp_path / "state.json",
        backoff=(0.01,),
    ).run()
    assert code == 0 and log.read_text().split() == ["1.0.0", "1.1.0"]


def test_ordinary_crashes_are_restarted_with_backoff_and_a_clean_exit_stops(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app")
    log = tmp_path / "boots.log"
    counter = tmp_path / "n"
    make_slot(
        inst,
        "1.0.0",
        textwrap.dedent(f"""
        import pathlib
        c = pathlib.Path({str(counter)!r})
        n = int(c.read_text()) + 1 if c.exists() else 1
        c.write_text(str(n))
        open({str(log)!r}, 'a').write('run\\n')
        raise SystemExit(1 if n < 3 else 0)
    """),
    )
    inst.adopt("1.0.0")
    code = Launcher(
        installer=inst,
        component_id="app",
        command=[sys.executable, "{current}/run.py"],
        state_path=tmp_path / "state.json",
        backoff=(0.01,),
    ).run()
    assert code == 0 and log.read_text().split() == ["run", "run", "run"]


def test_a_confirmed_update_is_no_longer_counted(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app")
    log = tmp_path / "boots.log"
    make_slot(inst, "1.1.0", log_line("1.1.0", log) + "raise SystemExit(0)\n")
    inst.adopt("1.1.0")
    state = StateStore(tmp_path / "state.json")
    with state.transaction() as s:
        s.component("app").installed = "1.1.0"  # confirmed: no pending record
    for _ in range(5):
        Launcher(
            installer=inst,
            component_id="app",
            command=[sys.executable, "{current}/run.py"],
            state_path=state.path,
            settings=UpdateSettings(max_boot_attempts=1),
            backoff=(0.01,),
        ).run()
    assert len(log.read_text().split()) == 5 and os.readlink(inst.current).endswith("1.1.0")


def test_the_cli_forwards_sigterm_to_the_child_and_stops(tmp_path):
    inst = SlotInstaller(tmp_path / "root", "app")
    marker = tmp_path / "started"
    make_slot(
        inst,
        "1.0.0",
        f"""
        import pathlib, signal, sys, time
        signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
        pathlib.Path({str(marker)!r}).write_text('up')
        time.sleep(30)
    """,
    )
    inst.adopt("1.0.0")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pai_update.launcher",
            "--root",
            str(tmp_path / "root"),
            "--component",
            "app",
            "--",
            sys.executable,
            "{current}/run.py",
        ]
    )
    try:
        deadline = time.time() + 15
        while not marker.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert marker.exists(), "the child never started"
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
