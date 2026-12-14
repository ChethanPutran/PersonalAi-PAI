"""Capability ids and parameter names in plugin manifests are snake_case (``plugin.action_name``, ``max_bytes``).

Rule (owner decision 2026-12-14): every dot-separated segment of a capability id and every parameter name, at any depth,
matches ``[a-z][a-z0-9]*(_[a-z0-9]+)*``. Released plugin versions are immutable, so the names that already break the rule
are listed below and may not grow: a NEW name outside the rule fails, and a legacy name that disappears must be removed
from the list (the test fails until it is). Rename a legacy name only in a new plugin version.

Built-in capabilities (backend) follow the same rule: ``tests/orchestration/test_builtin_quality.py``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

SNAKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
PLUGINS = Path(__file__).resolve().parents[1] / "plugins"

#: Capability ids that predate the rule (plugin id -> ids). `browser.fillForm` never worked: the code answers `fill_form`.
LEGACY_CAPABILITIES: dict[str, frozenset[str]] = {"browser_linux": frozenset({"browser.fillForm"})}

#: Parameter names that predate the rule (plugin id -> "capability:parameter").
LEGACY_PARAMETERS: dict[str, frozenset[str]] = {
    "browser_linux": frozenset(
        {"browser.book:startUrl", "browser.fillForm:submitSelector", "browser.navigate:waitUntil"}
    ),
    "camera_android": frozenset(
        {
            "camera.capture:maxDimension",
            "camera.capture:outputPath",
            "camera.capture:saveToGallery",
            "camera.record:durationMs",
            "camera.record:outputPath",
            "camera.record:saveToGallery",
        }
    ),
    "camera_linux": frozenset({"camera.capture:outputPath", "camera.record:durationMs", "camera.record:outputPath"}),
    "files": frozenset({"files.read:maxBytes"}),
    "files_android": frozenset({"files.read:maxBytes", "files.write:createDirs"}),
    "files_server": frozenset({"files.read:maxBytes"}),
    "input": frozenset(
        {
            "keyboard.type:delayMs",
            "mouse.click:spaceHeight",
            "mouse.click:spaceWidth",
            "mouse.move:spaceHeight",
            "mouse.move:spaceWidth",
            "mouse.scroll:spaceHeight",
            "mouse.scroll:spaceWidth",
        }
    ),
    "location": frozenset({"location.get:timeoutMs"}),
    "screen": frozenset({"screen.capture:outputPath"}),
    "shell": frozenset({"shell.exec:timeoutSec"}),
}


def _parameter_names(properties: object, prefix: str = "") -> Iterator[str]:
    if not isinstance(properties, dict):
        return
    for name, spec in properties.items():
        yield prefix + name
        if isinstance(spec, dict):
            yield from _parameter_names(spec.get("properties"), prefix + name + ".")
            items = spec.get("items")
            if isinstance(items, dict):
                yield from _parameter_names(items.get("properties"), prefix + name + "[].")


def _manifests() -> list[tuple[str, dict]]:
    return [(m["id"], m) for m in (json.loads(p.read_text()) for p in sorted(PLUGINS.glob("*/*/*/manifest.json")))]


MANIFESTS = _manifests()


def _bad_capabilities() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for pid, manifest in MANIFESTS:
        for cap in manifest.get("capabilities", []):
            if not all(SNAKE.match(part) for part in cap["id"].split(".")):
                found.setdefault(pid, set()).add(cap["id"])
    return found


def _bad_parameters() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for pid, manifest in MANIFESTS:
        for cap in manifest.get("capabilities", []):
            props = (cap.get("parameters") or {}).get("properties")
            for name in _parameter_names(props):
                if not all(SNAKE.match(part.replace("[]", "")) for part in name.split(".")):
                    found.setdefault(pid, set()).add(f"{cap['id']}:{name}")
    return found


def test_there_are_manifests_to_check():
    assert len(MANIFESTS) > 50


def test_no_new_capability_id_breaks_snake_case():
    found = _bad_capabilities()
    new = {pid: sorted(ids - LEGACY_CAPABILITIES.get(pid, frozenset())) for pid, ids in found.items()}
    assert not {k: v for k, v in new.items() if v}, f"capability ids must be snake_case segments: {new}"


def test_no_new_parameter_name_breaks_snake_case():
    found = _bad_parameters()
    new = {pid: sorted(names - LEGACY_PARAMETERS.get(pid, frozenset())) for pid, names in found.items()}
    assert not {k: v for k, v in new.items() if v}, f"parameter names must be snake_case: {new}"


def test_the_legacy_lists_only_shrink():
    cap_found, param_found = _bad_capabilities(), _bad_parameters()
    stale_caps = {p: sorted(i - cap_found.get(p, set())) for p, i in LEGACY_CAPABILITIES.items()}
    stale_params = {p: sorted(n - param_found.get(p, set())) for p, n in LEGACY_PARAMETERS.items()}
    stale = {k: v for k, v in {**stale_caps, **stale_params}.items() if v}
    assert not stale, f"these legacy names are gone: remove them from the list: {stale}"


@pytest.mark.parametrize("name", ["max_bytes", "output_path", "files.read_many", "x1", "a_b2_c"])
def test_the_rule_accepts_snake_case(name):
    assert all(SNAKE.match(part) for part in name.split("."))


@pytest.mark.parametrize(
    "name", ["maxBytes", "Max_bytes", "max__bytes", "_max", "max_", "1max", "fill-form", "fillForm"]
)
def test_the_rule_rejects_everything_else(name):
    assert not SNAKE.match(name)
