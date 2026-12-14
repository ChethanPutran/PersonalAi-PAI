"""Every capability of every plugin is named in that plugin's own tests (``plugins/<plugin id>/test_*.py``).

A capability that no test ever calls is found on a device instead. This is the standing form of the rule
``pai-check-plugin-versions`` applies to every NEW plugin and version (``new-version-needs-tests``).

Capabilities that were already untested when the rule started are listed in ``untested_capabilities.json`` as
``<plugin id> <capability>``: the list may only shrink. A NEW untested capability fails here; a capability that gets a
test must be removed from the list (the test fails until it is). Write the test, do not extend the list.
"""

from __future__ import annotations

import json
from pathlib import Path

from registry_kit import ENTRIES, version_key

TESTS = Path(__file__).resolve().parents[1] / "plugins"
LEGACY = Path(__file__).with_name("untested_capabilities.json")


def _latest() -> dict[str, dict]:
    newest: dict[str, tuple[tuple, dict]] = {}
    for e in ENTRIES:
        key = version_key(e.version)
        if e.plugin_id not in newest or key > newest[e.plugin_id][0]:
            newest[e.plugin_id] = (key, e.raw)
    return {pid: raw for pid, (_, raw) in newest.items()}


def _tested_text(pid: str) -> str:
    folder = TESTS / pid
    return (
        "\n".join(f.read_text(encoding="utf-8") for f in sorted(folder.rglob("test_*.py"))) if folder.is_dir() else ""
    )


def _untested() -> set[str]:
    out: set[str] = set()
    for pid, raw in _latest().items():
        text = _tested_text(pid)
        out |= {f"{pid} {c['id']}" for c in raw["capabilities"] if c["id"] not in text}
    return out


def test_no_new_capability_is_untested() -> None:
    new = _untested() - set(json.loads(LEGACY.read_text(encoding="utf-8")))
    assert not new, (
        "these capabilities are named in no test under plugin_registry/tests/plugins/<plugin id>/ "
        f"(write tests that call them, valid and hostile input): {sorted(new)}"
    )


def test_the_untested_list_only_shrinks() -> None:
    stale = set(json.loads(LEGACY.read_text(encoding="utf-8"))) - _untested()
    assert not stale, f"these now have a test: remove them from untested_capabilities.json: {sorted(stale)}"
