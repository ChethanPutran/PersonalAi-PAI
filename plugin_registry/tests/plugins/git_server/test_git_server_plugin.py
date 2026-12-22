"""git_server: read-only git with a repository that cannot make git run programs."""

import asyncio
import os
import shutil
import subprocess

import pytest
from registry_kit import load_artifact

GIT = load_artifact("git_server", "git_server_plugin")


def call(mod, cap, **params):
    return asyncio.run(mod.create_plugin({}).invoke(cap, params))


# ---------------------------------------------------------------------------------------------------------------- git

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.setenv(GIT.ROOTS_ENV, str(root))
    r = root / "proj"
    r.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Ann",
        "GIT_AUTHOR_EMAIL": "a@x.io",
        "GIT_COMMITTER_NAME": "Ann",
        "GIT_COMMITTER_EMAIL": "a@x.io",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }

    def run(*args):
        subprocess.run(["git", *args], cwd=r, check=True, capture_output=True, env=env)

    run("init", "-q", "-b", "main")
    (r / "a.txt").write_text("one\n")
    run("add", "a.txt")
    run("commit", "-q", "-m", "first commit")
    (r / "a.txt").write_text("one\ntwo\n")
    run("commit", "-q", "-am", "second commit")
    (r / "a.txt").write_text("one\ntwo\nthree\n")
    (r / "new.txt").write_text("x")
    return r


@needs_git
def test_git_reads_status_log_diff_show_and_branches(repo):
    st = call(GIT, "git.status", path=str(repo))
    assert st["ok"] and st["branch"].startswith("main") and st["clean"] is False and st["changed"] == 2
    log = call(GIT, "git.log", path=str(repo), limit=5)
    assert log["count"] == 2 and "second commit" in log["text"].splitlines()[0]
    # 1.0.3: the same commits as objects, newest first (PAI-ORCH-034 4.4).
    assert [c["subject"] for c in log["commits"]] == ["second commit", "first commit"]
    assert all(set(c) == {"hash", "author", "date", "subject"} and c["hash"] for c in log["commits"])
    assert call(GIT, "git.log", path=str(repo), grep="first")["count"] == 1
    assert call(GIT, "git.log", path=str(repo), file="a.txt")["count"] == 2
    diff = call(GIT, "git.diff", path=str(repo))
    assert "+three" in diff["text"] and diff["empty"] is False
    assert "a.txt" in call(GIT, "git.diff", path=str(repo), stat_only=True)["text"]
    assert call(GIT, "git.diff", path=str(repo), ref="HEAD~1", ref2="HEAD")["ok"]
    show = call(GIT, "git.show", path=str(repo))
    assert "second commit" in show["text"] and "a.txt" in show["text"]
    branch = call(GIT, "git.branch", path=str(repo))
    assert "main" in branch["text"]
    assert branch["branches"] == [{"name": "main", "current": True, "commit": branch["branches"][0]["commit"]}]


@needs_git
def test_git_refuses_unsafe_input_and_places(repo, tmp_path):
    p = str(repo)
    for bad in ("--output=/tmp/x", "-p", "a b", "x;y", ""):
        assert call(GIT, "git.show", path=p, ref=bad).get("error") in ("bad_parameter", None)
    assert call(GIT, "git.show", path=p, ref="--output=/tmp/pwned")["error"] == "bad_parameter"
    assert call(GIT, "git.log", path=p, file="../../etc/passwd")["error"] == "bad_parameter"
    assert call(GIT, "git.log", path=p, file="/etc/passwd")["error"] == "bad_parameter"
    assert call(GIT, "git.log", path=p, file="--all")["error"] == "bad_parameter"
    assert call(GIT, "git.status", path=str(tmp_path))["error"] == "path_outside_allowed_roots"
    assert call(GIT, "git.status", path="/etc")["error"] == "path_denied"
    assert call(GIT, "git.status", path=str(repo.parent / "missing"))["error"] == "file_not_found"
    plain = repo.parent / "plain"
    plain.mkdir()
    assert call(GIT, "git.status", path=str(plain))["error"] == "not_a_repository"
    assert call(GIT, "git.status")["error"] == "missing_required_param"


@needs_git
def test_a_repository_cannot_make_git_run_its_own_programs(repo, tmp_path):
    marker = tmp_path / "pwned"
    cfg = repo / ".git" / "config"
    cfg.write_text(
        cfg.read_text() + f"\n[core]\n\tfsmonitor = touch {marker}\n\thooksPath = {repo}\n"
        f"[diff]\n\texternal = touch {marker}\n"
    )
    for cap in ("git.status", "git.diff", "git.log", "git.show"):
        call(GIT, cap, path=str(repo))
    assert not marker.exists()


@needs_git
def test_git_output_is_capped(repo, monkeypatch):
    monkeypatch.setattr(GIT, "OUTPUT_MAX", 50)
    out = call(GIT, "git.show", path=str(repo), patch=True)
    assert out["ok"] and out["truncated"] is True and len(out["text"]) <= 50


@needs_git
def test_a_folder_inside_a_parent_repository_outside_the_allowed_root_is_refused(tmp_path, monkeypatch):
    """ISS-0162: the allowed folder is not itself a repository but sits inside one (a stray ``git init`` in a parent)."""
    outer = tmp_path / "outer"
    inner = outer / "allowed"
    inner.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(outer)], check=True, capture_output=True,
                   env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"})
    (outer / "leak.txt").write_text("secret")
    monkeypatch.setenv(GIT.ROOTS_ENV, str(inner))
    out = call(GIT, "git.status", path=str(inner))
    assert out["ok"] is False and out["error"] in ("not_a_repository", "path_outside_allowed_roots")
    assert "leak.txt" not in str(out)
