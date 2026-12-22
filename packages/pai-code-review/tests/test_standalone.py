"""pai-code-review stands alone: it imports nothing from the PAI backend or the device agent."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "pai_code_review"
FORBIDDEN = ("pai", "pai_device", "pai_update")


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


def test_no_module_imports_pai() -> None:
    offenders = {
        f"{path.name}: {root}" for path in SRC.glob("*.py") for root in _imported_roots(path) if root in FORBIDDEN
    }
    assert not offenders, f"pai-code-review must not import the PAI runtime: {sorted(offenders)}"


def test_importing_every_module_loads_no_pai_package() -> None:
    modules = sorted(f"pai_code_review.{p.stem}" for p in SRC.glob("*.py") if p.stem != "__init__")
    code = (
        "import importlib, sys\n"
        f"for m in {modules!r}: importlib.import_module(m)\n"
        "bad = sorted(n for n in sys.modules if n.split('.')[0] in ('pai', 'pai_device', 'pai_update'))\n"
        "print(','.join(bad))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def test_only_the_standard_library_is_imported() -> None:
    """The package declares no dependencies; a third-party import would break `pip install pai-code-review`."""
    allowed = set(sys.stdlib_module_names) | {"__future__", "pai_code_review"}
    offenders = {
        f"{path.name}: {root}" for path in SRC.glob("*.py") for root in _imported_roots(path) if root not in allowed
    }
    assert not offenders, f"pai-code-review is standard library only: {sorted(offenders)}"


def test_the_console_script_answers_help() -> None:
    from pai_code_review.cli import main

    try:
        main(["--help"])
    except SystemExit as exc:
        assert exc.code == 0
    else:
        raise AssertionError("--help should exit")
