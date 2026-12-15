"""docker_server (newest version): ``docker.ps`` returns ``containers``, one object per container, next to the old
``entries`` text, and every capability's real result fits its declared ``outputSchema``. The docker command is faked."""

from __future__ import annotations

import asyncio
import json
import subprocess

import pytest
from jsonschema import Draft202012Validator
from registry_kit import latest_manifest, load_artifact

DOCKER = load_artifact("docker_server", "docker_server_plugin")
MANIFEST = latest_manifest("docker_server")
SCHEMAS = {c["id"]: c["outputSchema"] for c in MANIFEST["capabilities"]}
CAPABILITIES = [
    "docker.ps",
    "docker.logs",
    "docker.inspect",
    "docker.stats",
    "docker.start",
    "docker.stop",
    "docker.restart",
]
FIELDS = ("name", "image", "state", "status", "ports", "created")


def _row(**kw: object) -> str:
    base = {
        "Names": "web",
        "Image": "nginx:1.27",
        "State": "running",
        "Status": "Up 2 hours",
        "Ports": "0.0.0.0:80->80/tcp",
        "CreatedAt": "2026-12-01 10:30:00 +0000 UTC",
    }
    base.update(kw)
    return json.dumps(base)


@pytest.fixture
def docker(monkeypatch):
    """Answers every docker call from ``answers[verb]``; records the argument lists (never a shell string)."""
    answers: dict[str, str] = {}
    calls: list[list[str]] = []

    def run(argv, **kw):
        assert isinstance(argv, list) and kw.get("env") is not None
        calls.append(argv[1:])
        return subprocess.CompletedProcess(argv, 0, answers.get(argv[1], "").encode(), b"")

    monkeypatch.setattr(DOCKER.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(DOCKER.subprocess, "run", run)
    return answers, calls


def call(cap: str, **params: object) -> dict:
    return asyncio.run(DOCKER.create_plugin({}).invoke(cap, params))


def fits(cap: str, result: dict) -> dict:
    errors = [e.message for e in Draft202012Validator(SCHEMAS[cap]).iter_errors(result)]
    assert not errors, (cap, result, errors)
    return result


def test_the_manifest_names_exactly_the_capabilities_tested_here() -> None:
    assert sorted(SCHEMAS) == sorted(CAPABILITIES) == sorted(DOCKER.CAPABILITIES)


def test_containers_is_declared_with_typed_fields() -> None:
    spec = SCHEMAS["docker.ps"]["properties"]["containers"]
    assert spec["type"] == "array" and spec["items"]["type"] == "object"
    assert {k: v["type"] for k, v in spec["items"]["properties"].items()} == dict.fromkeys(FIELDS, "string")
    assert {"entries", "count"} <= set(SCHEMAS["docker.ps"]["properties"])  # the old fields stay


def test_ps_returns_one_object_per_container_aligned_with_entries(docker) -> None:
    answers, calls = docker
    answers["ps"] = "\n".join(
        [
            _row(),
            _row(Names="job", Image="worker", State="exited", Status="Exited (1) 3 hours ago", Ports=""),
            _row(Names="db", State="paused", Status="Up 1 day (Paused)", CreatedAt="2026-11-30 23:15:09 +0200 EET"),
        ]
    )
    out = fits("docker.ps", call("docker.ps", all=True))
    assert "--all" in calls[0] and "--format" in calls[0]
    assert out["count"] == 3 == len(out["containers"])
    assert out["entries"].splitlines()[0] == "web\tnginx:1.27\trunning\tUp 2 hours\t0.0.0.0:80->80/tcp"  # unchanged
    for line, c in zip(out["entries"].splitlines(), out["containers"], strict=True):
        assert line.split("\t") == [c[k] for k in FIELDS[:5]]
    exited = [c["name"] for c in out["containers"] if c["state"] == "exited"]
    assert exited == ["job"] and out["containers"][1]["status"] == "Exited (1) 3 hours ago"
    assert out["containers"][0]["created"] == "2026-12-01T10:30:00Z"
    assert out["containers"][2]["created"] == "2026-11-30T21:15:09Z"  # converted to UTC


def test_ps_handles_hostile_and_odd_docker_output(docker) -> None:
    answers, _ = docker
    answers["ps"] = "\n".join(
        [
            _row(Names="evil\tname\nsecond", Status="Up\r\n1h", CreatedAt="yesterday-ish"),
            "not json at all",
            "[1, 2, 3]",
            '"a string"',
            "null",
            json.dumps({"Names": None, "Image": 42, "State": ["x"], "Ports": {"80": 1}}),
            "",
        ]
    )
    out = fits("docker.ps", call("docker.ps"))
    assert out["count"] == 2 == len(out["containers"]) == len(out["entries"].splitlines())
    first, odd = out["containers"]
    assert first["name"] == "evil name second" and first["status"] == "Up 1h"
    assert first["created"] == "yesterday-ish"  # not docker's date format: kept as given
    assert odd == {"name": "", "image": "42", "state": '["x"]', "status": "", "ports": '{"80": 1}', "created": ""}
    for line, c in zip(out["entries"].splitlines(), out["containers"], strict=True):
        assert line.split("\t") == [c[k] for k in FIELDS[:5]]


def test_ps_with_no_containers_and_a_bad_name(docker) -> None:
    _, calls = docker
    assert fits("docker.ps", call("docker.ps")) == {"ok": True, "count": 0, "entries": "", "containers": []}
    assert call("docker.ps", name="a;b")["error"] == "bad_parameter" and len(calls) == 1


def test_every_capability_result_fits_its_output_schema(docker) -> None:
    answers, _ = docker
    answers.update(
        {
            "ps": _row() + "\n",
            "logs": "2026 token=abc ok\n",
            "inspect": json.dumps(
                [{"Config": {"Image": "nginx", "Env": ["A=1"]}, "State": {"Status": "running", "ExitCode": 0}}]
            ),
            "stats": json.dumps({"Name": "web", "CPUPerc": "1%", "MemUsage": "1MiB", "MemPerc": "1%", "NetIO": "1kB"}),
            "start": "web\n",
            "stop": "web\n",
            "restart": "web\n",
        }
    )
    results = {
        "docker.ps": call("docker.ps"),
        "docker.logs": call("docker.logs", container="web"),
        "docker.inspect": call("docker.inspect", container="web"),
        "docker.stats": call("docker.stats"),
        "docker.start": call("docker.start", container="web"),
        "docker.stop": call("docker.stop", container="web"),
        "docker.restart": call("docker.restart", container="web"),
    }
    assert sorted(results) == sorted(CAPABILITIES)
    for cap, result in results.items():
        assert fits(cap, result)["ok"] is True, cap
