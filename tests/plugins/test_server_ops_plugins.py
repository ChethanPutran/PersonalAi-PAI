"""system_server, git_server and docker_server: the Python plugins that tell a server's story and act on it with guards."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REGISTRY = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"


def _latest(pid):
    return max((d.name for d in (REGISTRY / pid).iterdir()), key=lambda v: tuple(int(x) for x in v.split(".")))


def load(pid: str, module: str):
    path = REGISTRY / pid / _latest(pid) / "linux" / "artifact" / f"{module}.py"
    spec = importlib.util.spec_from_file_location(f"{pid}_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SYS = load("system_server", "system_server_plugin")
GIT = load("git_server", "git_server_plugin")
DOCKER = load("docker_server", "docker_server_plugin")


def manifest(pid):
    return json.loads((REGISTRY / pid / _latest(pid) / "linux" / "manifest.json").read_text())


def call(mod, cap, **params):
    return asyncio.run(mod.create_plugin({}).invoke(cap, params))


@pytest.mark.parametrize("pid,mod", [("system_server", SYS), ("git_server", GIT), ("docker_server", DOCKER)])
def test_manifest_and_code_offer_the_same_capabilities_on_server_devices_only(pid, mod):
    m = manifest(pid)
    assert (
        m["id"] == pid and m["type"] == "python" and m["deviceTypes"] == ["server"] and m["runtime"]["kind"] == "server"
    )
    assert [c["id"] for c in m["capabilities"]] == list(mod.CAPABILITIES)
    assert (
        REGISTRY / pid / _latest(pid) / "linux" / "artifact" / m["platforms"]["linux"]["artifact"].split("/")[-1]
    ).is_file()
    assert call(mod, "nope.nope")["error"] == "unknown_capability"


def test_every_capability_that_acts_or_exposes_private_text_asks_first():
    asks = {
        c["id"]: c["requireConfirmation"]
        for pid in ("system_server", "git_server", "docker_server")
        for c in manifest(pid)["capabilities"]
    }
    for cid in (
        "process.kill",
        "process.list",
        "network.check",
        "docker.start",
        "docker.stop",
        "docker.restart",
        "docker.logs",
        "docker.inspect",
        "git.log",
        "git.diff",
        "git.show",
    ):
        assert asks[cid] is True, cid
    from pai.common.enums.permission import RiskLevel
    from pai.security.consent.binding import BOUND_PARAMETERS
    from pai.security.risk.registry import CAPABILITY_RISK_REGISTRY

    for cid in asks:
        assert cid in CAPABILITY_RISK_REGISTRY, cid  # none falls back to the default risk
    assert BOUND_PARAMETERS["process.kill"] == ("pid",) and BOUND_PARAMETERS["docker.restart"] == ("container",)
    assert CAPABILITY_RISK_REGISTRY["process.kill"] == RiskLevel.HIGH == CAPABILITY_RISK_REGISTRY["docker.stop"]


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


def test_redact_blanks_secret_looking_values():
    assert SYS.redact("run --api-key sk-123 --user bob token=abc") == "run --api-key *** --user bob token=***"
    assert (
        DOCKER.redact("Authorization: Bearer abcdefghijklmnop12 password=hunter2")
        == "Authorization: Bearer *** password=***"
    )


# ---------------------------------------------------------------------------------------------------------------- git

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv(GIT.ROOTS_ENV, str(root))
    r = root / "proj"
    r.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Ann",
        "GIT_AUTHOR_EMAIL": "a@x.io",
        "GIT_COMMITTER_NAME": "Ann",
        "GIT_COMMITTER_EMAIL": "a@x.io",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }

    def run(*args):
        subprocess.run(["git", *args], cwd=r, check=True, capture_output=True, env=env)

    run("init", "-q", "-b", "main")
    (r / "a.txt").write_text("one\n")
    run("add", "a.txt")
    run("commit", "-q", "-m", "first commit")
    (r / "a.txt").write_text("one\ntwo\n")
    run("commit", "-q", "-am", "second commit")
    (r / "a.txt").write_text("one\ntwo\nthree\n")
    (r / "new.txt").write_text("x")
    return r


@needs_git
def test_git_reads_status_log_diff_show_and_branches(repo):
    st = call(GIT, "git.status", path=str(repo))
    assert st["ok"] and st["branch"].startswith("main") and st["clean"] is False and st["changed"] == 2
    log = call(GIT, "git.log", path=str(repo), limit=5)
    assert log["count"] == 2 and "second commit" in log["text"].splitlines()[0]
    assert call(GIT, "git.log", path=str(repo), grep="first")["count"] == 1
    assert call(GIT, "git.log", path=str(repo), file="a.txt")["count"] == 2
    diff = call(GIT, "git.diff", path=str(repo))
    assert "+three" in diff["text"] and diff["empty"] is False
    assert "a.txt" in call(GIT, "git.diff", path=str(repo), stat_only=True)["text"]
    assert call(GIT, "git.diff", path=str(repo), ref="HEAD~1", ref2="HEAD")["ok"]
    show = call(GIT, "git.show", path=str(repo))
    assert "second commit" in show["text"] and "a.txt" in show["text"]
    assert "main" in call(GIT, "git.branch", path=str(repo))["text"]


@needs_git
def test_git_refuses_unsafe_input_and_places(repo, tmp_path):
    p = str(repo)
    for bad in ("--output=/tmp/x", "-p", "a b", "x;y", ""):
        assert call(GIT, "git.show", path=p, ref=bad).get("error") in ("bad_parameter", None)
    assert call(GIT, "git.show", path=p, ref="--output=/tmp/pwned")["error"] == "bad_parameter"
    assert call(GIT, "git.log", path=p, file="../../etc/passwd")["error"] == "bad_parameter"
    assert call(GIT, "git.log", path=p, file="/etc/passwd")["error"] == "bad_parameter"
    assert call(GIT, "git.log", path=p, file="--all")["error"] == "bad_parameter"
    assert call(GIT, "git.status", path=str(tmp_path))["error"] == "path_outside_allowed_roots"
    assert call(GIT, "git.status", path="/etc")["error"] == "path_denied"
    assert call(GIT, "git.status", path=str(repo.parent / "missing"))["error"] == "file_not_found"
    plain = repo.parent / "plain"
    plain.mkdir()
    assert call(GIT, "git.status", path=str(plain))["error"] == "not_a_repository"
    assert call(GIT, "git.status")["error"] == "missing_required_param"


@needs_git
def test_a_repository_cannot_make_git_run_its_own_programs(repo, tmp_path):
    marker = tmp_path / "pwned"
    cfg = repo / ".git" / "config"
    cfg.write_text(
        cfg.read_text() + f"\n[core]\n\tfsmonitor = touch {marker}\n\thooksPath = {repo}\n"
        f"[diff]\n\texternal = touch {marker}\n"
    )
    for cap in ("git.status", "git.diff", "git.log", "git.show"):
        call(GIT, cap, path=str(repo))
    assert not marker.exists()


@needs_git
def test_git_output_is_capped(repo, monkeypatch):
    monkeypatch.setattr(GIT, "OUTPUT_MAX", 50)
    out = call(GIT, "git.show", path=str(repo), patch=True)
    assert out["ok"] and out["truncated"] is True and len(out["text"]) <= 50


# -------------------------------------------------------------------------------------------------------------- docker


class _Docker:
    """Stands in for the docker command: records the argument list and answers from a table."""

    def __init__(self, monkeypatch, answers):
        self.calls, self.answers = [], answers
        monkeypatch.setattr(DOCKER.shutil, "which", lambda _: "/usr/bin/docker")
        monkeypatch.setattr(DOCKER.subprocess, "run", self.run)

    def run(self, argv, **kw):
        assert isinstance(argv, list) and kw.get("env") is not None  # never a shell string
        self.calls.append(argv[1:])
        out, code, err = self.answers(argv[1:])
        return subprocess.CompletedProcess(argv, code, out.encode(), err.encode())


def test_docker_reads_and_changes_one_container_at_a_time(monkeypatch):
    ps = json.dumps({"Names": "web", "Image": "nginx", "State": "running", "Status": "Up 2h", "Ports": "80/tcp"})
    inspect = json.dumps(
        [
            {
                "Config": {"Image": "nginx", "Env": ["DB_PASSWORD=hunter2", "MODE=prod"]},
                "State": {
                    "Status": "running",
                    "Running": True,
                    "StartedAt": "t",
                    "ExitCode": 0,
                    "Health": {"Status": "healthy"},
                },
                "HostConfig": {"RestartPolicy": {"Name": "always"}},
                "RestartCount": 2,
                "NetworkSettings": {"Ports": {"80/tcp": None}},
                "Mounts": [{"Source": "/srv", "Destination": "/data", "RW": False}],
            }
        ]
    )

    def answers(argv):
        verb = argv[0]
        return {
            "ps": (ps + "\n", 0, ""),
            "inspect": (inspect, 0, ""),
            "logs": ("2026 password=hunter2 started\nok\n", 0, ""),
            "restart": ("web\n", 0, ""),
            "stats": (
                json.dumps({"Name": "web", "CPUPerc": "1%", "MemUsage": "10MiB", "MemPerc": "1%", "NetIO": "1kB"})
                + "\n",
                0,
                "",
            ),
        }[verb]

    d = _Docker(monkeypatch, answers)
    assert call(DOCKER, "docker.ps", all=True)["entries"] == "web\tnginx\trunning\tUp 2h\t80/tcp\n"
    assert "--all" in d.calls[0]
    info = call(DOCKER, "docker.inspect", container="web")
    assert (
        info["env_names"] == ["DB_PASSWORD", "MODE"]
        and "hunter2" not in json.dumps(info)
        and info["mounts"] == ["/srv -> /data (ro)"]
    )
    logs = call(DOCKER, "docker.logs", container="web", tail=5, since="30m")
    assert "hunter2" not in logs["text"] and "password=***" in logs["text"] and ["--since", "30m"] == d.calls[-1][-3:-1]
    assert call(DOCKER, "docker.restart", container="web") == {"ok": True, "container": "web", "action": "restart"}
    assert d.calls[-1] == ["restart", "web"]
    assert call(DOCKER, "docker.stats")["count"] == 1


def test_docker_refuses_bad_names_and_reports_why_it_failed(monkeypatch):
    d = _Docker(monkeypatch, lambda argv: ("", 1, "Error: No such container: nope"))
    for bad in ("web; rm -rf /", "-f", "../x", "", "a b", "$(id)"):
        assert call(DOCKER, "docker.stop", container=bad)["error"] == "bad_parameter"
    assert call(DOCKER, "docker.logs", container="web", since="forever")["error"] == "bad_parameter"
    assert call(DOCKER, "docker.ps", name="x;y")["error"] == "bad_parameter"
    assert d.calls == []  # nothing reached docker
    assert call(DOCKER, "docker.stop", container="nope")["error"] == "container_not_found"
    _Docker(monkeypatch, lambda argv: ("", 1, "permission denied while trying to connect to the Docker daemon socket"))
    assert call(DOCKER, "docker.ps")["error"] == "permission_denied"
    monkeypatch.setattr(DOCKER.shutil, "which", lambda _: None)
    assert call(DOCKER, "docker.ps")["error"] == "docker_not_available"
