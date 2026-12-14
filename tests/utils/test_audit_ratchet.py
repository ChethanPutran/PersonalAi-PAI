"""scripts/audit_ratchet.py: report parsing, comparison with the baseline and the --update guard (pip-audit is not run)."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "audit_ratchet.py"


@pytest.fixture(scope="module")
def ratchet() -> ModuleType:
    spec = importlib.util.spec_from_file_location("audit_ratchet", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["audit_ratchet"] = module
    spec.loader.exec_module(module)
    return module


def _report(tmp_path: Path, deps: dict[str, list[str]]) -> Path:
    body = {"dependencies": [{"name": n, "version": "1", "vulns": [{"id": i} for i in ids]} for n, ids in deps.items()]}
    path = tmp_path / "audit.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def test_report_is_reduced_to_unique_ids_per_lowercase_package(ratchet: ModuleType) -> None:
    report = {
        "dependencies": [
            {"name": "Starlette", "vulns": [{"id": "B"}, {"id": "A"}, {"id": "A"}]},
            {"name": "ok", "vulns": []},
        ]
    }
    assert ratchet.advisories_from_report(report) == {"starlette": ["A", "B"]}


def test_only_advisories_missing_from_the_baseline_are_new(ratchet: ModuleType) -> None:
    fresh = ratchet.new_advisories({"a": ["1", "2"], "b": ["9"]}, {"a": ["1"]})
    assert fresh == {"a": ["2"], "b": ["9"]}


def test_run_passes_on_the_baseline_and_fails_on_a_new_advisory(ratchet: ModuleType, tmp_path: Path) -> None:
    baseline = tmp_path / "base.json"
    baseline.write_text(json.dumps({"a": ["1"]}), encoding="utf-8")
    assert ratchet.main([str(_report(tmp_path, {"a": ["1"]})), "--baseline", str(baseline)]) == 0
    assert ratchet.main([str(_report(tmp_path, {"a": ["1", "2"]})), "--baseline", str(baseline)]) == 1


def test_update_refuses_growth_unless_allowed(ratchet: ModuleType, tmp_path: Path) -> None:
    baseline = tmp_path / "base.json"
    baseline.write_text(json.dumps({"a": ["1"]}), encoding="utf-8")
    grown = str(_report(tmp_path, {"a": ["1", "2"]}))
    assert ratchet.main([grown, "--baseline", str(baseline), "--update"]) == 1
    assert json.loads(baseline.read_text(encoding="utf-8")) == {"a": ["1"]}
    assert ratchet.main([grown, "--baseline", str(baseline), "--update", "--allow-growth"]) == 0
    assert json.loads(baseline.read_text(encoding="utf-8")) == {"a": ["1", "2"]}
