"""system_server: a trailing newline does not pass the host and service-name patterns (ISS-0167)."""

import asyncio

from registry_kit import load_artifact

SYS = load_artifact("system_server", "system_server_plugin")


def call(cap, **params):
    return asyncio.run(SYS.create_plugin({}).invoke(cap, params))


def test_host_and_service_name_must_match_in_full():
    assert call("network.check", host="localhost\n")["error"] == "bad_parameter"
    assert call("service.status", name="nginx\n")["error"] == "bad_parameter"


def test_every_capability_answers_hostile_input_without_an_exception():
    for cap in ("system.info", "system.cpu", "system.memory", "system.disk", "process.list"):
        assert isinstance(call(cap, path="relative\n"), dict), cap
    assert call("system.disk", path="relative\n")["ok"] is False
    assert call("process.kill", pid="not-a-pid")["ok"] is False
