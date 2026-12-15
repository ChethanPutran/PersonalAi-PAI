"""docker_server: read and change one container at a time, through a fake docker command."""

import asyncio
import json
import subprocess

import pytest
from registry_kit import latest_manifest, load_artifact

DOCKER = load_artifact("docker_server", "docker_server_plugin")


def call(mod, cap, **params):
    return asyncio.run(mod.create_plugin({}).invoke(cap, params))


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
    stats = call(DOCKER, "docker.stats")
    assert stats["count"] == 1
    # 1.0.3: the same rows as objects (PAI-ORCH-034 4.4); percentages are numbers.
    assert stats["containers"] == [
        {"name": "web", "memory": "10MiB", "network": "1kB", "cpu_percent": 1.0, "memory_percent": 1.0}
    ]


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


@pytest.mark.parametrize(
    "cap",
    ["docker.ps", "docker.logs", "docker.inspect", "docker.stats", "docker.start", "docker.stop", "docker.restart"],
)
def test_the_capability_meets_the_description_floor(cap):
    """1.0.3 (PAI-ORCH-034 4.7): at least 60 characters, every parameter described."""
    spec = next(c for c in latest_manifest("docker_server")["capabilities"] if c["id"] == cap)
    assert len(spec["description"]) >= 60
    assert all(p.get("description") for p in (spec["parameters"].get("properties") or {}).values())
