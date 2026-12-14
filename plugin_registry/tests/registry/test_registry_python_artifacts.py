"""Every Python plugin artifact in the registry is standalone and implements what its manifest declares.

The artifacts are parsed, never imported (importing would need playwright, httpx...). Four rules, over EVERY version:
the code dispatches every manifest capability, offers nothing the manifest does not declare (a documented legacy alias
aside), imports no ``pai`` code, and every third-party import is in the manifest ``dependencies``.
"""

from __future__ import annotations

import ast
import re

import pytest
from registry_kit import (
    ENTRIES,
    Entry,
    imported_top_level_modules,
    parse_artifact,
    python_artifacts,
    string_literals,
    third_party,
)

PYTHON = python_artifacts(ENTRIES)
# Names a plugin may still answer to after a manifest renamed them (kept so an old plan keeps working).
LEGACY_ALIASES = {"browser.fill_form", "browser.fillForm"}
# pip distribution name -> import name, where they differ.
IMPORT_NAME = {"pyyaml": "yaml", "pillow": "PIL", "beautifulsoup4": "bs4", "opencv-python": "cv2"}
# Released versions are immutable: a defect fixed in a LATER version is recorded here, not hidden (strict: when the
# gap no longer exists the entry must go). browser 1.0.1/1.0.2 declare `browser.fillForm` but the code answers only to
# `browser.fill_form`; 1.0.3 fixed it (see its changelog).
UNHANDLED_IN_RELEASED = {
    ("browser/1.0.1/linux", "browser.fillForm"),
    ("browser/1.0.2/linux", "browser.fillForm"),
}
CAPABILITY_ID = re.compile(r"^[a-z_]+\.[A-Za-z_]+$")


def _dist_name(requirement: str) -> str:
    return re.split(r"[<>=!~\[; ]", requirement, maxsplit=1)[0].strip().lower().replace("_", "-")


def _import_name(requirement: str) -> str:
    dist = _dist_name(requirement)
    return IMPORT_NAME.get(dist, dist.replace("-", "_"))


def _compared_capabilities(tree: ast.AST) -> set[str]:
    """String literals compared against a name called capability/cap, plus a module-level CAPABILITIES tuple."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id in {"capability", "cap"}:
            for comparator in node.comparators:
                for sub in ast.walk(comparator):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        found.add(sub.value)
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "CAPABILITIES" for t in node.targets
        ):
            found |= {s.value for s in ast.walk(node.value) if isinstance(s, ast.Constant) and isinstance(s.value, str)}
    return {c for c in found if CAPABILITY_ID.match(c)}


def _sources(e: Entry):
    return [f for f in e.artifact_files() if f.suffix == ".py"]


def test_there_are_python_plugins() -> None:
    assert len(PYTHON) >= 15


@pytest.mark.parametrize("e", PYTHON, ids=lambda e: e.test_id)
def test_the_code_handles_every_capability_the_manifest_declares(e: Entry) -> None:
    missing: set[str] = set()
    for source in _sources(e):
        literals = string_literals(parse_artifact(source))
        missing |= {c["id"] for c in e.raw["capabilities"] if c["id"] not in literals}
    known = {cid for (tid, cid) in UNHANDLED_IN_RELEASED if tid == e.test_id}
    assert missing == known, f"unhandled {sorted(missing - known)}; recorded but now handled {sorted(known - missing)}"


@pytest.mark.parametrize("e", PYTHON, ids=lambda e: e.test_id)
def test_the_code_offers_nothing_the_manifest_does_not_declare(e: Entry) -> None:
    declared = {c["id"] for c in e.raw["capabilities"]}
    for source in _sources(e):
        extra = _compared_capabilities(parse_artifact(source)) - declared - LEGACY_ALIASES
        assert not extra, f"{source.name} answers to undeclared capabilities {sorted(extra)}"


@pytest.mark.parametrize("e", PYTHON, ids=lambda e: e.test_id)
def test_an_artifact_is_standalone_no_pai_import(e: Entry) -> None:
    for source in _sources(e):
        mods = imported_top_level_modules(parse_artifact(source))
        assert not mods & {"pai", "pai_device"}, f"{source.name} imports PAI code: it must stand alone"


@pytest.mark.parametrize("e", PYTHON, ids=lambda e: e.test_id)
def test_every_third_party_import_is_a_declared_dependency(e: Entry) -> None:
    declared = {_import_name(d) for d in e.raw.get("dependencies") or []}
    for source in _sources(e):
        siblings = {p.stem for p in source.parent.glob("*.py")}
        used = third_party(imported_top_level_modules(parse_artifact(source)), siblings)
        assert used <= declared, f"{source.name} imports {sorted(used - declared)} but the manifest does not list them"


@pytest.mark.parametrize("e", PYTHON, ids=lambda e: e.test_id)
def test_a_python_artifact_never_runs_a_shell_string(e: Entry) -> None:
    for source in _sources(e):
        for node in ast.walk(parse_artifact(source)):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                assert not (isinstance(node.value, ast.Constant) and node.value.value is True), source.name
