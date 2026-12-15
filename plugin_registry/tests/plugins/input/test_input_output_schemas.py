"""The native Input plugin (``input``, newest version): all 8 capabilities are called through the C ABI against a MOCK
remote-desktop portal on a private D-Bus (``plugin_registry/shared/testing``), and each real result, success and
failure, must fit the capability's declared ``outputSchema``.

Nothing here touches the real keyboard, pointer, screen or desktop permissions: the mock portal only records the
events the plugin would have sent.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, host_result, library
from registry_kit import REGISTRY, latest_manifest

sys.path.insert(0, str(REGISTRY.parent / "shared" / "testing"))
from portal_harness import MockPortal, PluginSession, PrivateBus, base_env

SCHEMAS = {c["id"]: c["outputSchema"] for c in latest_manifest("input")["capabilities"]}
ALL_CAPABILITIES = [
    "input.start",
    "input.status",
    "input.stop",
    "keyboard.type",
    "keyboard.key",
    "mouse.move",
    "mouse.click",
    "mouse.scroll",
]


class Rig:
    """A private desktop with a mock portal and one plugin process."""

    def __init__(self, tmp: Path, so: Path, **mock_env: str) -> None:
        self.bus = PrivateBus(tmp)
        self.portal = MockPortal(self.bus, tmp, **mock_env)
        env = {"PAI_INPUT_CONSENT": "1", "PAI_INPUT_START_TIMEOUT": "5"}
        self.plugin = PluginSession(so, base_env(self.bus, tmp, **env))

    def call(self, cap: str, **params: object) -> dict:
        out = self.plugin.call(cap, params)
        return {**host_result(out), "_error": out["error"]}

    def close(self) -> None:
        self.plugin.close()
        self.portal.close()
        self.bus.close()


@pytest.fixture
def rig(tmp_path):
    so = library("input", "libpai_input.so", "PAI_INPUT_SO")
    made: list[Rig] = []

    def _rig(**mock_env: str) -> Rig:
        made.append(Rig(tmp_path, so, **mock_env))
        return made[-1]

    yield _rig
    for r in made:
        r.close()


def fits(cap: str, result: dict) -> dict:
    """The real result must fit the declared schema as it is (real booleans, integers, a list of screens)."""
    shown = {k: v for k, v in result.items() if k != "_error"}
    assert not conforms(SCHEMAS[cap], shown), (cap, shown, conforms(SCHEMAS[cap], shown))
    return result


def test_the_manifest_declares_a_schema_for_exactly_the_capabilities_tested_here() -> None:
    assert sorted(SCHEMAS) == sorted(ALL_CAPABILITIES)
    for schema in SCHEMAS.values():
        Draft202012Validator.check_schema(schema)
        assert set(schema.get("required", [])) <= set(schema["properties"])


def test_every_capability_succeeds_and_its_result_fits_its_output_schema(rig) -> None:
    r = rig(MOCK_STREAMS="0,0,1920,1080;1920,0,1366,768")
    idle = fits("input.status", r.call("input.status"))
    assert idle["active"] is False
    start = fits("input.start", r.call("input.start"))
    assert start["active"] is True and start["already_active"] is False and start["keyboard"] is True
    assert start["screens"][0] == {"x": 0, "y": 0, "w": 1920, "h": 1080}
    assert start["desktop"] == {"x": 0, "y": 0, "w": 3286, "h": 1080} and "several monitors" in start["hint"]
    assert fits("input.start", r.call("input.start"))["already_active"] is True
    assert fits("input.status", r.call("input.status"))["pointer"] is True
    assert fits("keyboard.type", r.call("keyboard.type", text="Hi!", delayMs=0))["typed"] == 3
    key = fits("keyboard.key", r.call("keyboard.key", keys="ctrl+shift+t", count=2))
    assert key["keys"] == "ctrl+shift+t" and key["count"] == 2
    move = fits("mouse.move", r.call("mouse.move", x=10, y=20))
    assert (move["screen_x"], move["screen_y"]) == (10, 20)
    click = fits("mouse.click", r.call("mouse.click", x=5, y=5, button="right", count=2))
    assert click["button"] == "right" and click["count"] == 2 and click["moved"] is True
    assert fits("mouse.click", r.call("mouse.click"))["moved"] is False
    scroll = fits("mouse.scroll", r.call("mouse.scroll", dy=3))
    assert scroll["dy"] == 3 and scroll["dx"] == 0
    assert fits("input.stop", r.call("input.stop"))["active"] is False


def test_every_input_action_is_refused_with_a_code_until_input_start_succeeded(rig) -> None:
    r = rig()
    valid = {
        "keyboard.type": {"text": "a"},
        "keyboard.key": {"keys": "a"},
        "mouse.move": {"x": 1, "y": 1},
        "mouse.click": {"x": 1, "y": 1},
        "mouse.scroll": {"dy": 1},
    }
    for cap, params in valid.items():
        out = r.call(cap, **params)
        assert out["ok"] is False and out["_error"] == "input_not_started" and out["message"], (cap, out)
        fits(cap, out)
    assert r.portal.calls() == []  # nothing reached the (mock) desktop
    # status and stop stay available and say so in the declared shape
    assert fits("input.status", r.call("input.status"))["ok"] is True
    assert fits("input.stop", r.call("input.stop"))["ok"] is True


def test_hostile_input_is_refused_after_start_and_sends_nothing(rig) -> None:
    r = rig()
    assert r.call("input.start")["ok"] is True
    sent = len(r.portal.calls())
    hostile = {
        "keyboard.type": [{}, {"text": "x" * 501}, {"text": "a\x07b"}, {"text": "ok", "delayMs": 500}],
        "keyboard.key": [{}, {"keys": "ctrl+nonsense"}, {"keys": "hyper+a"}, {"keys": "a", "count": 9999}],
        "mouse.move": [{}, {"x": "left", "y": 1}, {"x": 99999, "y": 99999}],
        "mouse.click": [{"x": 1, "y": 1, "button": "laser"}, {"x": 99999, "y": 1}, {"x": 1, "y": 1, "count": 9999}],
        "mouse.scroll": [{}, {"dy": 99999}],
    }
    for cap, cases in hostile.items():
        for params in cases:
            out = r.call(cap, **params)
            assert out["ok"] is False and out["_error"] == out["_error"].lower() and out["message"], (cap, params, out)
            fits(cap, out)
    assert len(r.portal.calls()) == sent


def test_a_user_who_declines_makes_input_start_fail_in_the_declared_shape(rig) -> None:
    r = rig(MOCK_START_CODE="1")
    out = r.call("input.start")
    assert out["ok"] is False and out["_error"] == "input_denied" and "declined" in out["hint"]
    fits("input.start", out)
    assert fits("input.status", r.call("input.status"))["active"] is False


@pytest.mark.parametrize("cap", ALL_CAPABILITIES)
def test_the_capability_meets_the_description_floor(cap: str) -> None:
    """1.0.3 (PAI-ORCH-034 4.7): at least 60 characters, every parameter described, and the keyboard/mouse actions an
    agent might use to operate an app point to computer.* (which targets observed elements)."""
    spec = next(c for c in latest_manifest("input")["capabilities"] if c["id"] == cap)
    assert len(spec["description"]) >= 60
    assert all(p.get("description") for p in (spec["parameters"].get("properties") or {}).values())
    if cap in ("keyboard.type", "keyboard.key", "mouse.click"):
        assert "computer.*" in spec["description"]
