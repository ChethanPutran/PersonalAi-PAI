"""Shared helpers for the registry-wide plugin tests (``test_registry_*.py``): one entry per shipped manifest."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REGISTRY = Path(__file__).resolve().parents[1] / "plugins"


@dataclass(frozen=True)
class Entry:
    """One ``<folder>/<version>/<platform>/manifest.json`` of the registry."""

    path: Path
    raw: dict[str, Any]
    folder: str
    version: str
    platform: str

    @property
    def plugin_id(self) -> str:
        return str(self.raw["id"])

    @property
    def test_id(self) -> str:
        return f"{self.folder}/{self.version}/{self.platform}"

    @property
    def version_dir(self) -> Path:
        return self.path.parent.parent

    @property
    def artifact_dir(self) -> Path:
        return self.path.parent / "artifact"

    def artifact_files(self) -> list[Path]:
        """The files the manifest names (``<platform>/<file>`` is ``<platform>/artifact/<file>`` on disk)."""
        out: list[Path] = []
        for platform, spec in (self.raw.get("platforms") or {}).items():
            parts = Path(spec["artifact"]).parts
            out.append(self.version_dir / platform / "artifact" / Path(*parts[1:]))
        return out


def load_entries() -> list[Entry]:
    entries = []
    for path in sorted(REGISTRY.glob("*/*/*/manifest.json")):
        folder, version, platform = path.relative_to(REGISTRY).parts[:3]
        entries.append(Entry(path, json.loads(path.read_text(encoding="utf-8")), folder, version, platform))
    return entries


ENTRIES = load_entries()


def version_key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def python_artifacts(entries: list[Entry]) -> list[Entry]:
    return [e for e in entries if e.raw.get("type") == "python"]


def parse_artifact(path: Path) -> ast.Module:
    """Parse an artifact WITHOUT importing it (importing would need its third-party dependencies)."""
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def string_literals(tree: ast.AST) -> set[str]:
    return {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def imported_top_level_modules(tree: ast.AST) -> set[str]:
    """Absolute imports only (``import a.b``, ``from a import b``); relative imports are siblings."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def third_party(names: set[str], siblings: set[str]) -> set[str]:
    return {n for n in names if n not in sys.stdlib_module_names and n not in siblings and n != "__future__"}


# ── loading an artifact the way the device agent does (path -> module), shared by the per-plugin tests ────────────────


def latest_version(folder: str) -> str:
    return max((d.name for d in (REGISTRY / folder).iterdir() if d.is_dir()), key=version_key)


def load_artifact(folder: str, module: str, platform: str = "linux", version: str | None = None):
    """Import ``<folder>/<version>/<platform>/artifact/<module>.py`` (latest version unless given)."""
    import importlib.util

    path = REGISTRY / folder / (version or latest_version(folder)) / platform / "artifact" / f"{module}.py"
    spec = importlib.util.spec_from_file_location(f"{folder}_{module}_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def latest_manifest(folder: str, platform: str = "linux") -> dict[str, Any]:
    return json.loads((REGISTRY / folder / latest_version(folder) / platform / "manifest.json").read_text())


# ── a repository whose own config tries to make git run a program (ISS-0154 / ISS-0155) ──────────────────────────────
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "A",
    "GIT_AUTHOR_EMAIL": "a@x.io",
    "GIT_COMMITTER_NAME": "A",
    "GIT_COMMITTER_EMAIL": "a@x.io",
    "GIT_CONFIG_GLOBAL": "/dev/null",
}


def make_repo(root: Path, config: str, attributes: str = "") -> Path:
    r = root / "proj"
    r.mkdir(parents=True)
    run = lambda *a: subprocess.run(["git", *a], cwd=r, check=True, capture_output=True, env=GIT_ENV)
    run("init", "-q", "-b", "main")
    (r / "a.txt").write_text("one\n")
    if attributes:
        (r / ".gitattributes").write_text(attributes)
    run("add", "-A")
    run("commit", "-q", "-m", "c")
    (r / "a.txt").write_text("one\ntwo\n")
    cfg = r / ".git" / "config"
    cfg.write_text(cfg.read_text() + config)
    return r


def control_runs_marker(r: Path, marker: Path):
    """Sanity: unprotected git really executes the configured program in this repo."""
    marker.unlink(missing_ok=True)
    subprocess.run(["git", "status", "--porcelain"], cwd=r, capture_output=True, env=GIT_ENV)
    subprocess.run(["git", "diff"], cwd=r, capture_output=True, env=GIT_ENV)
    ran = marker.exists()
    marker.unlink(missing_ok=True)
    return ran


def load_light(dotted: str, file: str):
    """Import one backend module BY FILE, without running its package ``__init__``.

    The registry CI job installs only the small tools (no SQLAlchemy, NATS, ...), and ``pai.security/__init__`` imports the
    whole security manager. The risk table and the bound-parameter table are plain data modules, so load just those.
    """
    path = Path(__file__).resolve().parents[2] / "src" / "pai" / file
    spec = importlib.util.spec_from_file_location("_light_" + dotted.replace(".", "_"), path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
