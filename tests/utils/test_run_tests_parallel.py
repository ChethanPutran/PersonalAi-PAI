"""scripts/run_tests_parallel.py: summary parsing, directory discovery and the exit status (no repo suite is run)."""
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_tests_parallel.py"


@pytest.fixture(scope="module")
def rtp():
    spec = importlib.util.spec_from_file_location("run_tests_parallel", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["run_tests_parallel"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_summary_line_is_read_whatever_order_pytest_prints_it_in(rtp):
    out = "....\nFAILED a.py::t - x\n3 failed, 77 passed, 5 skipped, 21 warnings in 16.51s\n"
    assert rtp.parse_summary(out) == {"failed": 3, "passed": 77, "skipped": 5, "warnings": 21}
    assert rtp.parse_summary("1 error in 0.1s") == {"errors": 1}
    assert rtp.parse_summary("113 passed in 14.56s") == {"passed": 113}


def test_no_summary_line_means_no_counts_not_a_crash(rtp):
    assert rtp.parse_summary("") == {}
    assert rtp.parse_summary("Traceback...\nValueError: boom") == {}
    assert rtp.parse_summary("3 passed things happened here") == {}          # no ' in ': not a summary line


def test_failing_lines_are_picked_and_capped(rtp):
    out = "\n".join(f"FAILED t{i}.py::x - boom" for i in range(20)) + "\nERROR t.py - no\n.... [ 5%]"
    lines = rtp.failing_lines(out, limit=3)
    assert lines[:3] == ["FAILED t0.py::x - boom", "FAILED t1.py::x - boom", "FAILED t2.py::x - boom"]
    assert lines[3] == "... and 18 more"
    assert rtp.failing_lines("all good") == []


def test_discovery_skips_leaks_pycache_and_empty_dirs_and_puts_the_biggest_first(rtp, tmp_path):
    for name, files in {"big": 3, "small": 1, "leaks": 2, "__pycache__": 1, "empty": 0}.items():
        d = tmp_path / "tests" / name
        d.mkdir(parents=True)
        for i in range(files):
            (d / f"test_{i}.py").write_text("")
    (tmp_path / "device" / "tests").mkdir(parents=True)
    (tmp_path / "device" / "tests" / "test_a.py").write_text("")
    assert rtp.discover(tmp_path) == ["tests/big", "tests/small", "device/tests"]


def test_the_real_repo_has_leaks_apart_and_every_other_directory_listed(rtp):
    found = rtp.discover()
    assert "tests/leaks" not in found and "tests/planning" in found and "device/tests" in found


def test_a_throwaway_secret_is_added_only_when_there_is_none(rtp):
    env = rtp.child_env({"PATH": "/bin"})
    assert len(env["SECURITY__JWT_SECRET"]) == 64 and len(env["SECURITY__ENCRYPTION_KEY"]) == 64
    assert env["SECURITY__JWT_SECRET"] != env["SECURITY__ENCRYPTION_KEY"]
    kept = rtp.child_env({"SECURITY__JWT_SECRET": "mine", "SECURITY__ENCRYPTION_KEY": "mine2"})
    assert kept["SECURITY__JWT_SECRET"] == "mine" and kept["SECURITY__ENCRYPTION_KEY"] == "mine2"


def test_exit_codes_zero_and_five_are_fine_anything_else_is_a_failure(rtp):
    mk = lambda code: rtp.DirResult("x", code, 0.1, Path("/dev/null"))
    assert mk(0).ok and mk(5).ok
    assert not mk(1).ok and not mk(2).ok and not mk(4).ok


def test_a_real_run_reports_a_passing_and_a_failing_project(rtp, tmp_path):
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir(); bad.mkdir()
    (good / "test_g.py").write_text("def test_a(): assert True\ndef test_b(): assert True\n")
    (bad / "test_b.py").write_text("def test_ok(): assert True\ndef test_boom(): assert 1 == 2\n")
    logs = tmp_path / "logs"; logs.mkdir()
    env = rtp.child_env()
    ok = rtp.run_one(str(good), logs, env)
    ko = rtp.run_one(str(bad), logs, env)
    assert ok.ok and ok.counts["passed"] == 2
    assert not ko.ok and ko.counts == {"failed": 1, "passed": 1} and any("test_boom" in f for f in ko.failures)
    assert "test_boom" in ko.log.read_text()
    assert "FAIL" in rtp.describe(ko) and rtp.describe(ok).startswith("ok")


def test_xdist_workers_can_be_added_for_a_directory(rtp, tmp_path):
    pytest.importorskip("xdist")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "test_x.py").write_text("\n".join(f"def test_{i}(): assert True" for i in range(6)))
    logs = tmp_path / "logs"; logs.mkdir()
    r = rtp.run_one(str(proj), logs, rtp.child_env(), ["-n", "2"])
    assert r.ok and r.counts["passed"] == 6          # xdist accepted the flag and every test still ran once
