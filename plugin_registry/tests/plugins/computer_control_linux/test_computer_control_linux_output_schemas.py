"""The native Computer control plugin (``computer_control_linux``, newest version): all 11 capabilities are called through
the C ABI and each real result, success and failure, must fit its declared ``outputSchema`` with real types (boolean
``ok`` / ``ready`` / ``truncated``, integer counts and coordinates, real arrays and objects, a screenshot as a blob).

Nothing touches the real desktop: input goes to a MOCK remote-desktop portal on a private D-Bus
(``plugin_registry/shared/testing``), screenshots come from a stub ``grim``, apps are throw-away ``.desktop`` files. The
deeper behaviour tests live in ``plugins/computer_control/<version>/linux/tests``.
"""

from __future__ import annotations

import stat
import struct
import sys
import zlib
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, host_result, library
from registry_kit import REGISTRY, latest_manifest

sys.path.insert(0, str(REGISTRY.parent / "shared" / "testing"))
from portal_harness import MockPortal, PluginSession, PrivateBus, base_env

MANIFEST = latest_manifest("computer_control")
CAPS = {c["id"]: c for c in MANIFEST["capabilities"]}
SCHEMAS = {cid: c["outputSchema"] for cid, c in CAPS.items()}
ALL_CAPABILITIES = [
    "computer.status",
    "computer.observe",
    "computer.click",
    "computer.long_press",
    "computer.type",
    "computer.key",
    "computer.scroll",
    "computer.swipe",
    "computer.apps.list",
    "computer.apps.launch",
    "computer.apps.foreground",
]


def tiny_png(width: int = 4, height: int = 3) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(b"\x00" + b"\x10\x20\x30" * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


class Desk:
    """One plugin process, with or without a mock portal, with a stub ``grim`` and a private applications folder."""

    def __init__(self, tmp: Path, so: Path) -> None:
        self.tmp, self.so = tmp, so
        self.bus: PrivateBus | None = None
        self.portal: MockPortal | None = None
        self.sessions: list[PluginSession] = []
        (tmp / "bin").mkdir(exist_ok=True)
        grim = tmp / "bin" / "grim"
        (tmp / "stub.png").write_bytes(tiny_png())
        grim.write_text('#!/bin/sh\n/bin/cp "$PAI_STUB_PNG" "$1"\n')
        grim.chmod(grim.stat().st_mode | stat.S_IXUSR)
        apps = tmp / "share" / "applications"
        apps.mkdir(parents=True)
        self.marker = tmp / "launched.txt"
        (apps / "org.test.Alpha.desktop").write_text(
            f'[Desktop Entry]\nType=Application\nName=Alpha Editor\nExec=/bin/sh -c "echo alpha > {self.marker}" %U\n'
        )
        (apps / "org.test.Term.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Terminal Thing\nExec=/bin/true\nTerminal=true\n"
        )

    def start(self, portal: bool = False, consent: bool = True, **env: str) -> PluginSession:
        if portal:
            self.bus = PrivateBus(self.tmp)
            self.portal = MockPortal(self.bus, self.tmp, MOCK_STREAMS="0,0,1920,1080")
        settings = {
            "PAI_CC_INPUT_CONSENT": "1" if consent else "0",
            "PAI_CC_SCREEN_CONSENT": "1" if consent else "0",
            "PAI_CC_INPUT_BACKEND": "portal" if portal else "xtest",
            "PAI_CC_START_TIMEOUT": "5",
            "PAI_STUB_PNG": str(self.tmp / "stub.png"),
            "XDG_DATA_DIRS": str(self.tmp / "share"),
            "XDG_DATA_HOME": str(self.tmp / "none"),
            **env,
        }
        session = PluginSession(self.so, base_env(self.bus, self.tmp, **settings), timeout=30)
        self.sessions.append(session)
        return session

    def close(self) -> None:
        for s in self.sessions:
            s.close()
        if self.portal:
            self.portal.close()
        if self.bus:
            self.bus.close()


@pytest.fixture
def desk(tmp_path):
    d = Desk(tmp_path, library("computer_control", "libpai_computer_control.so", "PAI_CC_SO"))
    yield d
    d.close()


def call(session: PluginSession, cap: str, **params: object) -> dict:
    """The result as the backend receives it (blob references turned into descriptors) plus the error code."""
    out = session.call(cap, params)
    return {**host_result(out), "_error": out["error"]}


def fits(cap: str, result: dict) -> dict:
    shown = {k: v for k, v in result.items() if k != "_error"}
    assert not conforms(SCHEMAS[cap], shown), (cap, shown, conforms(SCHEMAS[cap], shown))
    return result


def test_the_manifest_names_exactly_the_capabilities_tested_here() -> None:
    assert sorted(CAPS) == sorted(ALL_CAPABILITIES)
    for schema in SCHEMAS.values():
        Draft202012Validator.check_schema(schema)
        assert set(schema.get("required", [])) <= set(schema["properties"])
    # the flags are booleans, not text (computer_control_linux 1.0.2 declared ok / ready / truncated as strings)
    assert SCHEMAS["computer.status"]["properties"]["ready"]["type"] == "boolean"
    assert SCHEMAS["computer.observe"]["properties"]["truncated"]["type"] == "boolean"
    assert all(s["properties"]["ok"]["type"] == "boolean" for s in SCHEMAS.values())


def test_status_says_what_is_missing_with_real_types(desk) -> None:
    off = fits("computer.status", call(desk.start(consent=False), "computer.status"))
    assert off["ok"] is True and off["ready"] is False and off["platform"] == "linux"
    assert {"screen_permission", "input_permission"} <= set(off["missing"]) and off["how_to_fix"]
    assert set(off["features"]) == {"tree", "screenshot", "ocr", "input"} and off["features"]["ocr"] is False
    on = fits("computer.status", call(desk.start(consent=True), "computer.status"))
    assert "screen_permission" not in on["missing"] and "input_permission" not in on["missing"]


def test_observe_returns_the_screenshot_as_a_blob_not_base64(desk) -> None:
    s = desk.start()
    r = fits("computer.observe", call(s, "computer.observe", include_screenshot=True))
    assert r["ok"] is True and r["observation_id"].startswith("obs-") and r["truncated"] is False
    shot = r["screenshot"]
    assert (shot["width"], shot["height"]) == (4, 3)
    image = shot["image"]
    assert image["mime_type"] == "image/png" and image["size"] == len(tiny_png()) and len(image["sha256"]) == 64
    assert Path(image["path"]).read_bytes() == tiny_png() and "base64" not in str(r).lower()


def test_observe_without_an_accessibility_bus_fails_in_the_declared_shape(desk) -> None:
    r = fits("computer.observe", call(desk.start(), "computer.observe"))
    assert r["ok"] is False and r["_error"] == "a11y_unavailable" and r["message"] and "include_screenshot" in r["hint"]
    no_consent = fits("computer.observe", call(desk.start(consent=False), "computer.observe"))
    assert no_consent["_error"] == "screen_not_consented" and no_consent["message"]


def test_every_input_capability_succeeds_against_the_mock_portal_with_real_types(desk) -> None:
    s = desk.start(portal=True)
    click = fits("computer.click", call(s, "computer.click", x=400, y=300, count=2, button="right"))
    assert click["method"] == "pointer" and click["count"] == 2 and click["target"] == {"x": 400, "y": 300}
    press = fits("computer.long_press", call(s, "computer.long_press", x=50, y=60, duration_ms=120))
    assert press["method"] == "pointer" and press["duration_ms"] == 120 and press["target"] == {"x": 50, "y": 60}
    typed = fits("computer.type", call(s, "computer.type", text="héllo"))
    assert typed["method"] == "keyboard" and typed["typed"] == 5
    assert fits("computer.key", call(s, "computer.key", keys="ctrl+shift+t"))["keys"] == "ctrl+shift+t"
    scroll = fits("computer.scroll", call(s, "computer.scroll", direction="down", amount=3, x=100, y=100))
    assert (scroll["ok"], scroll["direction"], scroll["amount"]) == (True, "down", 3)
    swipe = fits("computer.swipe", call(s, "computer.swipe", **{"from": {"x": 10, "y": 10}, "to": {"x": 200, "y": 100}, "duration_ms": 100}))
    assert swipe["from"] == {"x": 10, "y": 10} and swipe["to"] == {"x": 200, "y": 100}


def test_apps_list_launch_and_foreground_fit_their_schemas(desk) -> None:
    s = desk.start()
    listing = fits("computer.apps.list", call(s, "computer.apps.list"))
    assert listing["count"] == 2 and [a["id"] for a in listing["apps"]] == ["org.test.Alpha", "org.test.Term"]
    none = fits("computer.apps.list", call(s, "computer.apps.list", query="zzz"))
    assert (none["ok"], none["apps"], none["count"]) == (True, [], 0)
    launched = fits("computer.apps.launch", call(s, "computer.apps.launch", id="org.test.Alpha"))
    assert launched["launched"] == {"id": "org.test.Alpha", "name": "Alpha Editor"}
    gone = fits("computer.apps.launch", call(s, "computer.apps.launch", name="nothing-here"))
    assert gone["ok"] is False and gone["_error"] == "app_not_found" and gone["message"]
    # no window manager here: foreground fails in the declared shape (a real desktop answers id, name and title)
    front = fits("computer.apps.foreground", call(s, "computer.apps.foreground"))
    assert front["ok"] is False and front["_error"] and front["message"]


@pytest.mark.parametrize(
    "cap,params,code",
    [
        ("computer.observe", {"max_nodes": 0}, "invalid_max_nodes"),
        ("computer.observe", {"max_nodes": "300"}, "invalid_max_nodes"),
        ("computer.observe", {"include_tree": False}, "nothing_to_observe"),
        ("computer.observe", {"include_tree": "false"}, "invalid_include_tree"),
        ("computer.click", {}, "missing_target"),
        ("computer.click", {"x": 1}, "missing_coordinates"),
        ("computer.click", {"x": "1", "y": "2"}, "missing_coordinates"),
        ("computer.click", {"x": 1e9, "y": 1}, "invalid_coordinates"),
        ("computer.click", {"x": 1, "y": 2, "button": "back"}, "invalid_button"),
        ("computer.click", {"x": 1, "y": 2, "count": 3}, "invalid_count"),
        ("computer.click", {"element_id": "e1"}, "no_observation"),
        ("computer.long_press", {"x": 1, "y": 2, "duration_ms": 5}, "invalid_duration"),
        ("computer.long_press", {}, "missing_target"),
        ("computer.type", {}, "missing_required_param"),
        ("computer.type", {"text": "a\x01"}, "invalid_text"),
        ("computer.type", {"text": "a" * 501}, "text_too_long"),
        ("computer.key", {}, "missing_required_param"),
        ("computer.key", {"keys": "hyper+a"}, "unknown_modifier"),
        ("computer.key", {"keys": "ctrl+nosuch"}, "unknown_key"),
        ("computer.scroll", {}, "missing_required_param"),
        ("computer.scroll", {"direction": "sideways"}, "invalid_direction"),
        ("computer.scroll", {"direction": "up", "amount": 99}, "invalid_amount"),
        ("computer.swipe", {}, "missing_required_param"),
        ("computer.swipe", {"from": "nope", "to": {"x": 1, "y": 2}}, "invalid_from"),
        ("computer.apps.launch", {}, "missing_required_param"),
    ],
)
def test_bad_parameters_are_refused_with_a_code_a_message_and_a_hint(desk, cap, params, code) -> None:
    r = fits(cap, call(desk.start(), cap, **params))
    assert r["ok"] is False and r["_error"] == code and r["error"] == code and r["message"], r


@pytest.mark.parametrize(
    "cap,params",
    [
        ("computer.click", {"x": 1, "y": 1}),
        ("computer.long_press", {"x": 1, "y": 1}),
        ("computer.type", {"text": "a"}),
        ("computer.key", {"keys": "a"}),
        ("computer.scroll", {"direction": "down"}),
        ("computer.swipe", {"from": {"x": 1, "y": 1}, "to": {"x": 2, "y": 2}}),
        ("computer.apps.launch", {"name": "x"}),
    ],
)
def test_nothing_acts_without_the_users_consent(desk, cap, params) -> None:
    r = fits(cap, call(desk.start(consent=False), cap, **params))
    assert r["ok"] is False and r["_error"] == "input_not_consented" and r["message"] and r["hint"]
    assert not desk.marker.exists()


COMPUTER_CAPABILITIES = [
    "computer.status",
    "computer.observe",
    "computer.click",
    "computer.long_press",
    "computer.type",
    "computer.key",
    "computer.scroll",
    "computer.swipe",
    "computer.apps.list",
    "computer.apps.launch",
    "computer.apps.foreground",
]


@pytest.mark.parametrize("cap", COMPUTER_CAPABILITIES)
def test_the_capability_meets_the_description_floor(cap: str) -> None:
    """1.0.5 (PAI-ORCH-034 4.7, manifest only: the library is byte-identical to 1.0.4): at least 60 characters, every
    parameter described, and the actions an agent uses to operate an app say they are preferred over mouse/keyboard."""
    spec = next(c for c in latest_manifest("computer_control")["capabilities"] if c["id"] == cap)
    assert len(spec["description"]) >= 60
    assert all(p.get("description") for p in (spec["parameters"].get("properties") or {}).values())
    if cap in ("computer.click", "computer.type", "computer.key"):
        assert "mouse" in spec["description"] and "keyboard" in spec["description"]


def test_the_1_0_5_library_is_the_1_0_4_library() -> None:
    """A manifest-only bump: the shipped library must not change without its source (computer.long_press gained
    `method` only in 1.0.6, the first rebuild on a host with libatspi2.0-dev and libxtst-dev; ISS-0339)."""
    folder = REGISTRY / "computer_control"
    old = (folder / "1.0.4" / "linux" / "artifact").glob("*.so")
    new = {p.name: p.read_bytes() for p in (folder / "1.0.5" / "linux" / "artifact").glob("*.so")}
    assert new and {p.name: p.read_bytes() for p in old} == new
