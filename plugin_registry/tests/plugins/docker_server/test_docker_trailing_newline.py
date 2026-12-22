"""docker_server: a trailing newline does not pass the name and window patterns (ISS-0167)."""

import asyncio

from registry_kit import load_artifact

DOCKER = load_artifact("docker_server", "docker_server_plugin")


def call(cap, **params):
    return asyncio.run(DOCKER.create_plugin({}).invoke(cap, params))


def test_container_and_since_values_must_match_in_full(monkeypatch):
    monkeypatch.setattr(DOCKER.shutil, "which", lambda _: None)  # a value that passed would fail differently
    assert call("docker.logs", container="web\n")["error"] == "bad_parameter"
    assert call("docker.logs", container="web", since="5m\n")["error"] == "bad_parameter"
    assert call("docker.ps", name="web\n")["error"] == "bad_parameter"


def test_every_capability_answers_hostile_input_with_a_refusal_not_an_exception(monkeypatch):
    monkeypatch.setattr(DOCKER.shutil, "which", lambda _: None)
    for cap in (
        "docker.ps",
        "docker.logs",
        "docker.inspect",
        "docker.stats",
        "docker.start",
        "docker.stop",
        "docker.restart",
    ):
        out = call(cap, container="web\n", name="web\n")
        assert out["ok"] is False, cap
