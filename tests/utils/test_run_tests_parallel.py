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
    assert rtp.parse_summary("3 passed things happened here") == {}  # no ' in ': not a summary line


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
    good.mkdir()
    bad.mkdir()
    (good / "test_g.py").write_text("def test_a(): assert True\ndef test_b(): assert True\n")
    (bad / "test_b.py").write_text("def test_ok(): assert True\ndef test_boom(): assert 1 == 2\n")
    logs = tmp_path / "logs"
    logs.mkdir()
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
    logs = tmp_path / "logs"
    logs.mkdir()
    r = rtp.run_one(str(proj), logs, rtp.child_env(), ["-n", "2"])
    assert r.ok and r.counts["passed"] == 6  # xdist accepted the flag and every test still ran once


# ---- which side runs (backend / frontend) -------------------------------------------------------------------------


def test_path_rules_pick_the_sides_like_the_ci_changes_job(rtp):
    s = rtp.sides_for
    assert s(["frontend/lib/app.dart"]) == {"backend": False, "frontend": True}
    assert s(["src/pai/api/routes/chat.py"]) == {"backend": True, "frontend": False}
    assert s(["tests/chat/test_x.py", "frontend/lib/a.dart"]) == {"backend": True, "frontend": True}
    for f in (
        "device/x.py",
        "prompts/a.j2",
        "config/config.yaml",
        "scripts/x.py",
        "pyproject.toml",
        "uv.lock",
        "pytest.ini",
    ):
        assert s([f]) == {"backend": True, "frontend": False}, f
    assert s([".github/workflows/tests.yml"]) == {"backend": True, "frontend": True}


def test_docs_and_the_commit_message_checker_need_no_tests(rtp):
    assert rtp.sides_for(["README.md", "frontend/README.md", "src/pai/agent/README.md", "design_docs/x.md"]) == {
        "backend": False,
        "frontend": False,
    }
    assert rtp.sides_for(["scripts/check_commit_msg.py"]) == {"backend": False, "frontend": False}
    assert rtp.sides_for([]) == {"backend": False, "frontend": False}


def test_the_rules_agree_with_the_workflow_file(rtp):
    wf = (Path(rtp.REPO) / ".github" / "workflows" / "tests.yml").read_text()
    for token in [
        *rtp.BACKEND_PREFIXES,
        *rtp.BACKEND_FILES,
        "frontend/",
        "*.md",
        rtp.WORKFLOW,
        "scripts/check_commit_msg.py",
    ]:
        assert token.rstrip("/") in wf, f"{token} is in the runner's rules but not in tests.yml (keep them in step)"


def test_registry_paths_need_the_backend_side_and_agree_with_its_workflow(rtp):
    for f in (
        "plugin_registry/tests/registry/test_registry_structure.py",
        "plugin_registry/plugins/files_server/1.1.7/linux/manifest.json",
        "src/pai/plugins/bump.py",
        "device/src/pai_device/plugins/x.py",
        "scripts/bump_plugin.py",
        ".github/workflows/plugin-manifests.yml",
    ):
        assert rtp.sides_for([f]) == {"backend": True, "frontend": False}, f
    assert rtp.sides_for(["plugin_registry/README.md"]) == {"backend": False, "frontend": False}
    wf = (Path(rtp.REPO) / rtp.REGISTRY_WORKFLOW).read_text()
    for token in (*rtp.REGISTRY_PREFIXES, *rtp.REGISTRY_FILES):
        assert token in wf, f"{token} is in the runner's registry rules but not in plugin-manifests.yml"
    assert "plugin_registry/tests" in rtp.discover()


def test_plan_flags_win_and_unknown_diff_means_both(rtp):
    both = {"backend": True, "frontend": True}
    assert rtp.plan_run(None, True, ["README.md"])[0] == both
    assert rtp.plan_run("frontend", False, ["src/a.py"])[0] == {"backend": False, "frontend": True}
    assert rtp.plan_run("backend", False, None)[0] == {"backend": True, "frontend": False}
    assert rtp.plan_run(None, False, None)[0] == both  # git could not say: fail safe, like CI
    assert rtp.plan_run(None, False, ["frontend/lib/a.dart"])[0] == {"backend": False, "frontend": True}
    sides, why = rtp.plan_run(None, False, ["a.md"])
    assert not any(sides.values()) and "none needs tests" in why


def test_touched_directories_go_first_and_none_is_dropped(rtp):
    dirs = ["tests/a", "tests/maps", "tests/planning", "device/tests"]
    out = rtp.touched_first(dirs, ["src/pai/planning/x.py", "tests/maps/test_m.py"])
    assert out[:2] == ["tests/maps", "tests/planning"] and sorted(out) == sorted(dirs)
    assert rtp.touched_first(dirs, None) == dirs and rtp.touched_first(dirs, []) == dirs


def test_changed_files_reads_a_real_git_repo(rtp, tmp_path):
    import subprocess

    def git(*a):
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", *a], cwd=tmp_path, check=True, capture_output=True
        )

    git("init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("1")
    git("add", ".")
    git("commit", "-qm", "base")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("switch", "-qc", "work")
    (tmp_path / "a.txt").write_text("2")  # uncommitted edit
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "n.dart").write_text("x")  # untracked
    assert rtp.changed_files(tmp_path) == ["a.txt", "frontend/n.dart"]
    assert rtp.changed_files(tmp_path / "nowhere") is None  # not a repo: the caller runs both


# ---- the flutter job ----------------------------------------------------------------------------------------------


def test_flutter_progress_and_failures_are_parsed(rtp):
    ok = "00:01 +5: a: t\n02:23 +1164: All tests passed!\n"
    assert rtp.parse_flutter(ok) == {"passed": 1164}
    bad = "00:24 +118 ~2 -15: Some tests failed.\n\nFailing tests:\n  a_test.dart: one\n  b_test.dart: two\n\nmore\n"
    assert rtp.parse_flutter(bad) == {"passed": 118, "skipped": 2, "failed": 15}
    assert rtp.flutter_failures(bad) == ["a_test.dart: one", "b_test.dart: two"]
    assert rtp.parse_flutter("") == {} and rtp.flutter_failures("fine") == []


def _fake_flutter(tmp_path, body):
    exe = tmp_path / "flutter"
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(0o755)
    return str(exe)


def test_frontend_job_skips_goldens_restores_the_lockfile_and_reports(rtp, tmp_path):
    repo = tmp_path / "repo"
    (repo / "frontend").mkdir(parents=True)
    lock = repo / "frontend" / "pubspec.lock"
    lock.write_text("original")
    fl = _fake_flutter(
        tmp_path, 'echo "skip=$PAI_SKIP_GOLDENS args=$*"; echo new > pubspec.lock; echo "00:02 +7: All tests passed!"\n'
    )
    logs = tmp_path / "logs"
    logs.mkdir()
    r = rtp.run_frontend(logs, {"PATH": "/usr/bin:/bin"}, fl, jobs=4, repo=repo)
    assert r.ok and r.counts == {"passed": 7} and r.path == "frontend"
    text = r.log.read_text()
    assert "skip=1" in text and "-j 4" in text and "-r expanded" in text
    assert lock.read_text() == "original"  # flutter's `pub get` rewrite is undone
    r2 = rtp.run_frontend(logs, {"PATH": "/usr/bin:/bin"}, fl, goldens=True, repo=repo)
    assert "skip=" in r2.log.read_text() and "skip=1" not in r2.log.read_text()


def test_a_failing_or_missing_flutter_is_a_failure_not_a_pass(rtp, tmp_path):
    repo = tmp_path / "repo"
    (repo / "frontend").mkdir(parents=True)
    logs = tmp_path / "logs"
    logs.mkdir()
    bad = _fake_flutter(
        tmp_path,
        'echo "00:03 +1 -1: Some tests failed."; echo; echo "Failing tests:"; echo "  x_test.dart: boom"; exit 1\n',
    )
    r = rtp.run_frontend(logs, {}, bad, repo=repo)
    assert not r.ok and r.counts == {"passed": 1, "failed": 1} and r.failures == ["x_test.dart: boom"]
    gone = rtp.run_frontend(logs, {}, str(tmp_path / "no-such-flutter"), repo=repo)
    assert not gone.ok and gone.exit_code == 127


def test_main_lists_the_plan_without_running_anything(rtp, capsys):
    assert rtp.main(["--only", "frontend", "--list"]) == 0
    out = capsys.readouterr().out
    assert "frontend: run" in out and "backend:  skip" in out
    assert rtp.main(["--all", "--list"]) == 0
    assert "tests/planning" in capsys.readouterr().out


def test_main_stops_when_the_frontend_is_needed_and_flutter_is_missing(rtp, monkeypatch, capsys):
    monkeypatch.setattr(rtp, "find_flutter", lambda explicit=None: None)
    assert rtp.main(["--only", "frontend"]) == 1
    assert "no flutter binary" in capsys.readouterr().err
