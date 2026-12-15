"""The registry tools work on the REAL layout: ``bump-plugin`` and ``pai-validate-manifests`` (ISS-0033, ISS-0069)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pai.plugins import bump
from pai.plugins.manifest_install import _main as validate_main

REPO = Path(__file__).resolve().parents[2]
REGISTRY = REPO / "plugin_registry" / "plugins"
BASELINE = REPO / "plugin_registry" / "lint_baseline.json"


@pytest.fixture
def registry(tmp_path: Path) -> Path:
    """A throwaway copy of two real plugins: a one-platform one and a two-platform one.

    ``computer_control`` is copied up to 1.0.2, its last version with BOTH platform builds (the Android build has moved
    on alone since), so that "bump a two-platform plugin" stays what the tests below mean.
    """
    root = tmp_path / "plugins"
    shutil.copytree(REGISTRY / "files_server", root / "files_server")
    shutil.copytree(
        REGISTRY / "computer_control",
        root / "computer_control",
        ignore=lambda _dir, names: [n for n in names if n.count(".") == 2 and n > "1.0.2"],
    )
    return root


def _newest(plugin_dir: Path) -> Path:
    """The newest version folder of a plugin (old versions are pruned, so no test may name one)."""
    return max((d for d in plugin_dir.iterdir() if d.is_dir()), key=lambda d: tuple(int(x) for x in d.name.split(".")))


def _tree(path: Path) -> dict[str, bytes]:
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


# ── bump-plugin ────────────────────────────────────────────────────────────────────────────────


def test_list_shows_every_plugin_with_its_platforms(registry: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert bump.main(["--list", "--registry", str(registry)]) == 0
    out = capsys.readouterr().out
    assert "files_server" in out and "android,linux" in out


def test_dry_run_writes_nothing(registry: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = _tree(registry)
    assert bump.main(["files_server", "patch", "--dry-run", "--registry", str(registry)]) == 0
    assert _tree(registry) == before
    assert "[dry-run]" in capsys.readouterr().out


def test_bump_copies_the_version_folder_and_leaves_the_old_one_untouched(registry: Path) -> None:
    old_version = max(
        (d.name for d in (registry / "files_server").iterdir()), key=lambda v: tuple(map(int, v.split(".")))
    )
    before = _tree(registry / "files_server" / old_version)
    rc = bump.main(["files_server", "minor", "--summary", "Adds a thing.", "--registry", str(registry)])
    assert rc == 0
    major, minor, _ = map(int, old_version.split("."))
    new_dir = registry / "files_server" / f"{major}.{minor + 1}.0"
    assert _tree(registry / "files_server" / old_version) == before  # a released version never changes
    manifest = json.loads((new_dir / "linux" / "manifest.json").read_text())
    assert manifest["version"] == new_dir.name
    assert manifest["changelog"]["summary"] == "Adds a thing."
    assert (new_dir / "linux" / "artifact").is_dir()


def test_bump_updates_the_manifest_of_every_platform(registry: Path) -> None:
    assert bump.main(["computer_control", "patch", "--summary", "Fix.", "--registry", str(registry)]) == 0
    new_dirs = [d for d in (registry / "computer_control").iterdir() if d.name.endswith(".3")]
    assert new_dirs, "the new version folder exists"
    manifests = list(new_dirs[0].glob("*/manifest.json"))
    assert {m.parent.name for m in manifests} == {"android", "linux"}
    assert {json.loads(m.read_text())["version"] for m in manifests} == {new_dirs[0].name}


def test_bump_leaves_the_old_versions_test_files_behind(registry: Path) -> None:
    """ISS-0347: a pytest file inside a version folder is run by no CI job; the new version must not inherit it."""
    from pai.plugins.versioning import VERSION_FOLDER_TEST_GLOB

    old = _newest(registry / "computer_control")
    assert list(old.rglob(VERSION_FOLDER_TEST_GLOB)), "the copied 1.0.2 still ships its old test file"
    assert bump.main(["computer_control", "patch", "--summary", "Fix.", "--registry", str(registry)]) == 0
    new = _newest(registry / "computer_control")
    assert new != old and not list(new.rglob(VERSION_FOLDER_TEST_GLOB))
    assert (new / "linux" / "tests" / "e2e_driver.py").is_file()  # helpers and fixtures are kept
    assert VERSION_FOLDER_TEST_GLOB == f"{bump.VERSION_FOLDER_TEST_PREFIX}*{bump.VERSION_FOLDER_TEST_SUFFIX}"


def test_a_changelog_summary_is_required(registry: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = _tree(registry)
    assert bump.main(["files_server", "patch", "--registry", str(registry)]) == 1
    assert "--summary" in capsys.readouterr().err
    assert _tree(registry) == before


def test_a_bumped_registry_passes_the_release_policy_checks(registry: Path) -> None:
    from pai.plugins.versioning import Policy, check_manifests, load_policy

    assert bump.main(["files_server", "patch", "--summary", "Fix.", "--registry", str(registry)]) == 0
    policy = load_policy(REPO)
    root = registry.parent / "repo"
    (root / "plugin_registry").mkdir(parents=True)
    shutil.move(str(registry), str(root / "plugin_registry" / "plugins"))
    local = Policy(**{**policy.__dict__, "registry": "plugin_registry/plugins"})
    assert check_manifests(local, root) == []


@pytest.mark.parametrize("target", ["0.0.1", "garbage"])
def test_a_version_that_is_not_higher_is_refused(registry: Path, target: str) -> None:
    assert bump.main(["files_server", target, "--summary", "x", "--registry", str(registry)]) == 1


def test_an_existing_version_is_refused(registry: Path) -> None:
    assert bump.main(["files_server", _newest(registry / "files_server").name, "--summary", "x", "--registry", str(registry)]) == 1


def test_the_console_entry_point_imports_without_the_scripts_folder() -> None:
    # ISS-0069: `bump-plugin = "scripts.bump_plugin:main"` raised ModuleNotFoundError outside a checkout.
    entry = next(line for line in (REPO / "pyproject.toml").read_text().splitlines() if line.startswith("bump-plugin"))
    target = entry.split("=", 1)[1].strip().strip('"')
    module, func = target.split(":")
    assert not module.startswith("scripts"), "the entry point must live in the installed package"
    code = f"import sys; sys.path.insert(0, {str(REPO / 'src')!r}); import {module} as m; assert callable(m.{func})"
    subprocess.run([sys.executable, "-I", "-c", code], check=True, cwd="/")


def test_the_scripts_wrapper_still_runs() -> None:
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "bump_plugin.py"), "--list", "--registry", str(REGISTRY)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0 and "browser" in r.stdout


# ── pai-validate-manifests ─────────────────────────────────────────────────────────────────────


def _bad_lint_manifest(root: Path) -> Path:
    """A copy of a real manifest whose object parameter has no `properties` (schema-valid, lint-unclean)."""
    src = _newest(REGISTRY / "files_server") / "linux" / "manifest.json"
    raw = json.loads(src.read_text())
    raw["id"] = "lintme"
    # schema-valid, but callers "will guess the shape" (the lint the released browser manifests trip)
    raw["capabilities"][0]["parameters"]["properties"]["opts"] = {"type": "object"}
    dest = root / "lintme" / "1.0.0" / "linux"
    dest.mkdir(parents=True)
    path = dest / "manifest.json"
    path.write_text(json.dumps(raw))
    return path


def test_a_directory_walk_lints_and_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _bad_lint_manifest(tmp_path)
    assert validate_main([str(tmp_path)]) == 1
    assert "LINT" in capsys.readouterr().err


def test_a_single_file_lint_fails_too(tmp_path: Path) -> None:
    assert validate_main([str(_bad_lint_manifest(tmp_path))]) == 1


def test_a_baselined_finding_passes_but_a_new_one_fails(tmp_path: Path) -> None:
    path = _bad_lint_manifest(tmp_path)
    from pai.plugins.manifest_install import lint_key, lint_manifest, load_manifest_file

    m = load_manifest_file(path)
    base = tmp_path / "baseline.json"
    base.write_text(json.dumps([lint_key(m, w) for w in lint_manifest(m)]))
    assert validate_main(["--lint-baseline", str(base), str(tmp_path)]) == 0
    base.write_text("[]")
    assert validate_main(["--lint-baseline", str(base), str(tmp_path)]) == 1


def test_a_map_with_typed_values_is_a_declared_shape_but_an_untyped_one_is_not(tmp_path: Path) -> None:
    """ISS-0346: ``additionalProperties: {type}`` (selector -> text) tells callers the shape; a bare object does not."""
    path = _bad_lint_manifest(tmp_path)
    raw = json.loads(path.read_text())
    opts = raw["capabilities"][0]["parameters"]["properties"]["opts"]
    opts["additionalProperties"] = {"type": "string"}
    path.write_text(json.dumps(raw))
    assert validate_main([str(tmp_path)]) == 0
    opts["additionalProperties"] = True
    path.write_text(json.dumps(raw))
    assert validate_main([str(tmp_path)]) == 1


def test_a_schema_error_still_fails(tmp_path: Path) -> None:
    path = _bad_lint_manifest(tmp_path)
    raw = json.loads(path.read_text())
    raw["surprise"] = 1
    path.write_text(json.dumps(raw))
    assert validate_main([str(tmp_path)]) == 1


def test_the_real_registry_is_clean_against_its_baseline() -> None:
    assert validate_main(["--lint-baseline", str(BASELINE), str(REGISTRY)]) == 0


def test_the_baseline_lists_only_findings_that_still_exist() -> None:
    from pai.plugins.manifest_install import lint_key, lint_manifest, load_manifest_file

    live = {
        lint_key(m, w)
        for m in (load_manifest_file(p) for p in sorted(REGISTRY.glob("*/*/*/manifest.json")))
        for w in lint_manifest(m)
    }
    assert set(json.loads(BASELINE.read_text())) == live, "regenerate or trim plugin_registry/lint_baseline.json"
