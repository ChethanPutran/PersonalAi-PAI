"""scripts/lint_ratchet.py: counting, comparison against the baseline and the --update guard (no tool is run)."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "lint_ratchet.py"


@pytest.fixture(scope="module")
def ratchet() -> ModuleType:
    spec = importlib.util.spec_from_file_location("lint_ratchet", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["lint_ratchet"] = module
    spec.loader.exec_module(module)
    return module


def test_findings_are_counted_per_file_and_rule(ratchet: ModuleType) -> None:
    findings = [
        ratchet.Finding("a.py", 1, "F401", "unused"),
        ratchet.Finding("a.py", 9, "F401", "unused"),
        ratchet.Finding("a.py", 3, "ANN001", "missing"),
        ratchet.Finding("b.py", 2, "F401", "unused"),
    ]
    assert ratchet.count(findings) == {"a.py": {"ANN001": 1, "F401": 2}, "b.py": {"F401": 1}}


def test_a_file_missing_from_the_baseline_must_be_clean(ratchet: ModuleType) -> None:
    comparison = ratchet.compare({"new.py": {"F401": 1}}, {"old.py": {"F401": 5}})
    assert comparison.regressions == {("new.py", "F401"): (0, 1)}


def test_existing_findings_are_tolerated_and_fixes_are_reported_as_improvements(ratchet: ModuleType) -> None:
    comparison = ratchet.compare({"a.py": {"F401": 2}}, {"a.py": {"F401": 3, "ANN001": 1}})
    assert comparison.regressions == {}
    assert comparison.improvements == {("a.py", "F401"): (3, 2), ("a.py", "ANN001"): (1, 0)}


def test_one_more_finding_in_a_known_file_is_a_regression(ratchet: ModuleType) -> None:
    comparison = ratchet.compare({"a.py": {"F401": 4}}, {"a.py": {"F401": 3}})
    assert comparison.regressions == {("a.py", "F401"): (3, 4)}


def test_only_files_limits_the_comparison(ratchet: ModuleType) -> None:
    current = {"a.py": {"F401": 9}, "b.py": {"F401": 1}}
    comparison = ratchet.compare(current, {"a.py": {"F401": 1}, "b.py": {"F401": 1}}, only_files={"b.py"})
    assert comparison.regressions == {}


def test_update_refuses_to_record_a_rise(ratchet: ModuleType) -> None:
    with pytest.raises(ValueError, match="refusing"):
        ratchet.merge_update({"a.py": {"F401": 4}}, {"a.py": {"F401": 3}}, allow_growth=False, only_files=None)


def test_update_with_allow_growth_records_the_rise(ratchet: ModuleType) -> None:
    merged = ratchet.merge_update({"a.py": {"F401": 4}}, {"a.py": {"F401": 3}}, allow_growth=True, only_files=None)
    assert merged == {"a.py": {"F401": 4}}


def test_partial_update_keeps_the_other_files_and_drops_a_file_that_became_clean(ratchet: ModuleType) -> None:
    baseline = {"a.py": {"F401": 3}, "b.py": {"F401": 2}}
    merged = ratchet.merge_update({}, baseline, allow_growth=False, only_files={"a.py"})
    assert merged == {"b.py": {"F401": 2}}


def test_mypy_error_lines_are_parsed_and_notes_are_ignored(ratchet: ModuleType) -> None:
    line = "src/pai/x.py:12: error: Function is missing a return type annotation  [no-untyped-def]"
    finding = ratchet._parse_mypy_line(line)
    assert (finding.path, finding.line, finding.code) == ("src/pai/x.py", 12, "no-untyped-def")
    assert ratchet._parse_mypy_line("src/pai/x.py:12: note: see docs") is None
    assert ratchet._parse_mypy_line("Success: no issues found") is None
