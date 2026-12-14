"""docker_server 1.0.1: every capability that asks first says why (``confirmationReason``), the dialog shows it."""

from __future__ import annotations

import pytest
from registry_kit import latest_manifest, load_artifact

PLUGIN = load_artifact("docker_server", "docker_server_plugin")
CAPABILITIES = [
    "docker.ps",
    "docker.logs",
    "docker.inspect",
    "docker.stats",
    "docker.start",
    "docker.stop",
    "docker.restart",
]
ASKS_FIRST = {"docker.inspect", "docker.logs", "docker.restart", "docker.start", "docker.stop"}


def _spec(cap: str) -> dict:
    return next(c for c in latest_manifest("docker_server")["capabilities"] if c["id"] == cap)


def test_the_manifest_lists_exactly_the_capabilities_the_code_answers_to() -> None:
    assert sorted(CAPABILITIES) == sorted(c["id"] for c in latest_manifest("docker_server")["capabilities"])
    assert sorted(CAPABILITIES) == sorted(PLUGIN.CAPABILITIES)


@pytest.mark.parametrize("cap", CAPABILITIES)
def test_a_capability_asks_first_exactly_when_it_is_meant_to_and_says_why(cap: str) -> None:
    spec = _spec(cap)
    assert bool(spec.get("requireConfirmation")) is (cap in ASKS_FIRST), cap
    reason = str(spec.get("confirmationReason") or "").strip()
    assert bool(reason) is (cap in ASKS_FIRST), f"{cap}: a reason only where it asks"
    if reason:
        assert len(reason) >= 30, f"{cap}: say what PAI wants to do"
