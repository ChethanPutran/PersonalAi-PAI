"""system_server: the numbers it reports, process list/kill and its guards."""

import asyncio
import os
import subprocess
import sys

import pytest
from registry_kit import load_artifact

SYS = load_artifact("system_server", "system_server_plugin")


def call(mod, cap, **params):
    return asyncio.run(mod.create_plugin({}).invoke(cap, params))


# ------------------------------------------------------------------------------------------------------------- system


@pytest.mark.skipif(not os.path.exists("/proc/meminfo"), reason="needs /proc")
def test_system_numbers_are_sane():
    mem = call(SYS, "system.memory")
    assert mem["ok"] and mem["total_mb"] > 0 and 0 <= mem["used_percent"] <= 100
    cpu = call(SYS, "system.cpu")
    assert cpu["ok"] and cpu["cores"] >= 1 and 0 <= cpu["usage_percent"] <= 100 and cpu["load_1m"] >= 0
    info = call(SYS, "system.info")
    assert info["ok"] and info["hostname"] and info["uptime_seconds"] > 0
    disk = call(SYS, "system.disk", path="/")
    assert disk["ok"] and disk["count"] == 1 and len(disk["entries"].split("\t")) == 6
    # 1.0.2: the same disks as objects (PAI-ORCH-034 4.4).
    (only,) = disk["disks"]
    assert only["mount"] == "/" and only["total_gb"] > 0 and 0 <= only["used_percent"] <= 100
    assert call(SYS, "system.disk", path="relative")["error"] == "bad_parameter"
    assert call(SYS, "system.disk", path="/definitely/not/here")["error"] == "file_not_found"


@pytest.mark.skipif(not os.path.exists("/proc/self/stat"), reason="needs /proc")
def test_process_list_finds_this_process_and_blanks_secrets(tmp_path):
    secret = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)", "--password", "hunter2", "token=abc123def"]
    )
    try:
        out = call(SYS, "process.list", name="time.sleep", limit=50)
        assert out["ok"] and out["count"] >= 1
        line = next(ln for ln in out["entries"].splitlines() if ln.startswith(f"{secret.pid}\t"))
        assert "hunter2" not in line and "abc123def" not in line and "***" in line
        # 1.0.2: the same processes as objects, secrets blanked there too (PAI-ORCH-034 4.4).
        proc = next(p for p in out["processes"] if p["pid"] == secret.pid)
        assert "hunter2" not in proc["command"] and "***" in proc["command"] and isinstance(proc["memory_mb"], float)
        assert [p["pid"] for p in out["processes"]] == [int(ln.split("\t")[0]) for ln in out["entries"].splitlines()]
        assert call(SYS, "process.list", sort="colour")["error"] == "bad_parameter"
        assert call(SYS, "process.list", sort="pid", limit=1)["count"] == 1
    finally:
        secret.kill()
        secret.wait()


@pytest.mark.skipif(not os.path.exists("/proc/self/stat"), reason="needs /proc")
def test_process_kill_stops_only_what_it_may():
    victim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert call(SYS, "process.kill", pid=victim.pid, signal="SEGV")["error"] == "bad_parameter"
        assert call(SYS, "process.kill", pid=1)["error"] == "refused"
        assert call(SYS, "process.kill", pid=os.getpid())["error"] == "refused"
        assert call(SYS, "process.kill", pid=os.getppid())["error"] == "refused"
        assert call(SYS, "process.kill")["error"] == "missing_required_param"
        done = call(SYS, "process.kill", pid=victim.pid)
        assert done["ok"] and done["signal"] == "TERM"
        assert victim.wait(timeout=5) != 0
        assert call(SYS, "process.kill", pid=victim.pid)["error"] == "process_not_found"
    finally:
        if victim.poll() is None:
            victim.kill()


def test_network_check_validates_and_reports(monkeypatch):
    assert call(SYS, "network.check", host="bad host!")["error"] == "bad_parameter"
    assert call(SYS, "network.check")["error"] == "bad_parameter"
    import socket

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        up = call(SYS, "network.check", host="127.0.0.1", port=port)
        assert up["reachable"] is True and up["latency_ms"] >= 0
    finally:
        srv.close()
    down = call(SYS, "network.check", host="127.0.0.1", port=port, timeout=1)
    assert down["ok"] and down["reachable"] is False


def test_service_status_validates_the_unit_name_and_copes_without_systemd(monkeypatch):
    assert call(SYS, "service.status", name="nginx; rm -rf /")["error"] == "bad_parameter"
    monkeypatch.setattr(SYS.shutil, "which", lambda _: None)
    assert call(SYS, "service.status", name="nginx")["error"] == "systemctl_not_available"
    assert call(SYS, "service.status")["error"] == "systemctl_not_available"
