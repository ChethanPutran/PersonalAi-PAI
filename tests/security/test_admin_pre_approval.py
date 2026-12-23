"""Which actions an admin's tester pre-approval may cover (ISS-0438)."""

from __future__ import annotations

import pytest

from pai.common.enums.permission import RiskLevel
from pai.security.consent.binding import BOUND_PARAMETERS
from pai.security.risk.pre_approval import admin_pre_approval_covers


@pytest.mark.parametrize("capability", ["files.read", "system.info", "docker.ps", "files.move"])
def test_low_and_medium_risk_are_covered(capability: str) -> None:
    assert admin_pre_approval_covers(capability)


@pytest.mark.parametrize("capability", ["files.write", "files.delete", "system.execute", "camera.stream"])
def test_high_and_critical_registry_risk_always_ask(capability: str) -> None:
    assert not admin_pre_approval_covers(capability)


@pytest.mark.parametrize("capability", sorted(BOUND_PARAMETERS))
def test_every_bound_capability_always_asks(capability: str) -> None:
    assert not admin_pre_approval_covers(capability, RiskLevel.LOW)


@pytest.mark.parametrize(("risk", "covered"), [("low", True), ("medium", True), ("high", False), ("critical", False)])
def test_the_manifest_risk_counts_for_unregistered_capabilities(risk: str, covered: bool) -> None:
    assert admin_pre_approval_covers("myplugin.action", risk) is covered
    assert admin_pre_approval_covers("myplugin.action", RiskLevel(risk)) is covered


def test_an_unknown_manifest_risk_fails_closed() -> None:
    assert not admin_pre_approval_covers("myplugin.action", "extreme")
