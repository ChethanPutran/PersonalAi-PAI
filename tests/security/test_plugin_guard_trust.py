"""PluginGuard keeps only the trusted-device store; the dead policy check is gone (ISS-0009)."""

import pytest

from pai.security.guards.plugin_guard import PluginGuard


@pytest.mark.asyncio
async def test_trust_round_trip(session_factory):
    guard = PluginGuard(session_factory)
    assert not await guard.is_device_trusted("u1", "d1")
    await guard.trust_device("u1", "d1")
    await guard.trust_device("u1", "d1")  # idempotent
    assert await guard.is_device_trusted("u1", "d1")
    assert not await guard.is_device_trusted("u2", "d1")
    await guard.untrust_device("u1", "d1")
    assert not await guard.is_device_trusted("u1", "d1")


def test_the_unused_policy_check_was_removed():
    assert not hasattr(PluginGuard, "check")
