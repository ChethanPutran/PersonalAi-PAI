"""The three server-operations plugins (system_server, git_server, docker_server) as a set: one contract, one confirmation rule."""

import asyncio

import pytest
from registry_kit import REGISTRY, latest_manifest, latest_version, load_artifact

SYS = load_artifact("system_server", "system_server_plugin")
GIT = load_artifact("git_server", "git_server_plugin")
DOCKER = load_artifact("docker_server", "docker_server_plugin")


def call(mod, cap, **params):
    return asyncio.run(mod.create_plugin({}).invoke(cap, params))


@pytest.mark.parametrize("pid,mod", [("system_server", SYS), ("git_server", GIT), ("docker_server", DOCKER)])
def test_manifest_and_code_offer_the_same_capabilities_on_server_devices_only(pid, mod):
    m = latest_manifest(pid)
    assert (
        m["id"] == pid and m["type"] == "python" and m["deviceTypes"] == ["server"] and m["runtime"]["kind"] == "server"
    )
    assert [c["id"] for c in m["capabilities"]] == list(mod.CAPABILITIES)
    assert (
        REGISTRY / pid / latest_version(pid) / "linux" / "artifact" / m["platforms"]["linux"]["artifact"].split("/")[-1]
    ).is_file()
    assert call(mod, "nope.nope")["error"] == "unknown_capability"


def test_every_capability_that_acts_or_exposes_private_text_asks_first():
    asks = {
        c["id"]: c["requireConfirmation"]
        for pid in ("system_server", "git_server", "docker_server")
        for c in latest_manifest(pid)["capabilities"]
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
    from registry_kit import load_light

    from pai.common.enums.permission import RiskLevel

    BOUND_PARAMETERS = load_light("binding", "security/consent/binding.py").BOUND_PARAMETERS
    CAPABILITY_RISK_REGISTRY = load_light("risk", "security/risk/registry.py").CAPABILITY_RISK_REGISTRY

    for cid in asks:
        assert cid in CAPABILITY_RISK_REGISTRY, cid  # none falls back to the default risk
    assert BOUND_PARAMETERS["process.kill"] == ("pid",) and BOUND_PARAMETERS["docker.restart"] == ("container",)
    assert CAPABILITY_RISK_REGISTRY["process.kill"] == RiskLevel.HIGH == CAPABILITY_RISK_REGISTRY["docker.stop"]


def test_redact_blanks_secret_looking_values():
    assert SYS.redact("run --api-key sk-123 --user bob token=abc") == "run --api-key *** --user bob token=***"
    assert (
        DOCKER.redact("Authorization: Bearer abcdefghijklmnop12 password=hunter2")
        == "Authorization: Bearer *** password=***"
    )
