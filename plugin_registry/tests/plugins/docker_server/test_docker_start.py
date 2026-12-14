"""``docker.start`` (``docker_server``): starts exactly one named container through an argument list, validates the name
before docker is reached, reports docker's own failures with stable codes, and its result fits its ``outputSchema``."""

from __future__ import annotations

import asyncio
import subprocess

import pytest
from jsonschema import Draft202012Validator
from registry_kit import latest_manifest, load_artifact

DOCKER = load_artifact("docker_server", "docker_server_plugin")


def start(**params):
    return asyncio.run(DOCKER.create_plugin({}).invoke("docker.start", params))


class FakeDocker:
    """Stands in for the docker command: records the argument list and answers with a fixed result."""

    def __init__(self, monkeypatch, out="web\n", code=0, err=""):
        self.calls: list[list[str]] = []
        self._answer = (out, code, err)
        monkeypatch.setattr(DOCKER.shutil, "which", lambda _: "/usr/bin/docker")
        monkeypatch.setattr(DOCKER.subprocess, "run", self._run)

    def _run(self, argv, **kwargs):
        assert isinstance(argv, list) and kwargs.get("env") is not None  # never a shell string
        self.calls.append(argv[1:])
        out, code, err = self._answer
        return subprocess.CompletedProcess(argv, code, out.encode(), err.encode())


def _spec():
    return next(c for c in latest_manifest("docker_server")["capabilities"] if c["id"] == "docker.start")


def test_docker_start_starts_one_container_with_an_argument_list(monkeypatch) -> None:
    fake = FakeDocker(monkeypatch)
    result = start(container="web")
    assert result == {"ok": True, "container": "web", "action": "start"}
    assert fake.calls == [["start", "web"]]
    Draft202012Validator(_spec()["outputSchema"]).validate(result)


@pytest.mark.parametrize("bad", ["web; rm -rf /", "-f", "../x", "", "a b", "$(id)", "web\nstop", "x" * 300, None, 7])
def test_docker_start_refuses_a_hostile_or_missing_container_before_docker_is_reached(monkeypatch, bad) -> None:
    fake = FakeDocker(monkeypatch)
    assert start(container=bad)["error"] == "bad_parameter"
    assert fake.calls == []


def test_docker_start_without_the_container_parameter_is_refused(monkeypatch) -> None:
    fake = FakeDocker(monkeypatch)
    assert start()["error"] == "bad_parameter" and fake.calls == []


def test_docker_start_reports_an_unknown_container_and_a_refused_socket_with_stable_codes(monkeypatch) -> None:
    FakeDocker(monkeypatch, out="", code=1, err="Error response from daemon: No such container: nope")
    missing = start(container="nope")
    assert missing["ok"] is False and missing["error"] == "container_not_found"
    FakeDocker(monkeypatch, out="", code=1, err="permission denied while trying to connect to the Docker daemon socket")
    assert start(container="web")["error"] == "permission_denied"


def test_docker_start_says_so_when_docker_is_not_installed(monkeypatch) -> None:
    monkeypatch.setattr(DOCKER.shutil, "which", lambda _: None)
    assert start(container="web")["error"] == "docker_not_available"


def test_docker_start_always_asks_first_and_says_why() -> None:
    spec = _spec()
    assert spec["requireConfirmation"] is True and spec["confirmationReason"].strip()
    assert spec["parameters"]["required"] == ["container"] and spec["permissions"] == ["process"]
