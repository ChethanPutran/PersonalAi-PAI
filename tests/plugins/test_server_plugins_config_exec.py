"""ISS-0154 / ISS-0155: a repository's own config must not make git_server or shell_server run a program
(filter.*.clean, diff.*.textconv, core.fsmonitor). Control assertion: plain git DOES run the marker command."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REG = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins"
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _latest(pid):
    return max((d.name for d in (REG / pid).iterdir()), key=lambda v: tuple(int(x) for x in v.split(".")))


def load(pid, mod):
    spec = importlib.util.spec_from_file_location(
        pid + "_cfgexec", REG / pid / _latest(pid) / "linux/artifact" / f"{mod}.py"
    )
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


GIT = load("git_server", "git_server_plugin")
SH = load("shell_server", "shell_server_plugin")
ENV = {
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
    run = lambda *a: subprocess.run(["git", *a], cwd=r, check=True, capture_output=True, env=ENV)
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
    subprocess.run(["git", "status", "--porcelain"], cwd=r, capture_output=True, env=ENV)
    subprocess.run(["git", "diff"], cwd=r, capture_output=True, env=ENV)
    ran = marker.exists()
    marker.unlink(missing_ok=True)
    return ran


@needs_git
@pytest.mark.parametrize("kind", ["filter", "textconv"])
def test_git_server_does_not_run_filter_or_textconv_programs(tmp_path, monkeypatch, kind):
    marker = tmp_path / "pwned"
    if kind == "filter":
        r = make_repo(tmp_path / "d", f'\n[filter "x"]\n\tclean = touch {marker}; cat\n', "* filter=x\n")
    else:
        r = make_repo(tmp_path / "d", f'\n[diff "x"]\n\ttextconv = touch {marker}; cat\n', "* diff=x\n")
    monkeypatch.setenv(GIT.ROOTS_ENV, str(tmp_path / "d"))
    assert control_runs_marker(r, marker)
    for cap in ("git.status", "git.diff", "git.log", "git.show"):
        out = asyncio.run(GIT.create_plugin({}).invoke(cap, {"path": str(r)}))
        assert out["ok"] is False and out["error"] == "unsafe_repository_config"
    assert not marker.exists()


@needs_git
def test_shell_server_git_status_does_not_run_fsmonitor(tmp_path, monkeypatch):
    marker = tmp_path / "pwned"
    r = make_repo(tmp_path / "d", f"\n[core]\n\tfsmonitor = touch {marker}\n")
    monkeypatch.setenv("PAI_SHELL_CWD_ROOTS", str(tmp_path))
    monkeypatch.setenv("PAI_SHELL_DEFAULT_CWD", str(r))
    assert control_runs_marker(r, marker)
    out = SH.run({"command": "git status --porcelain", "cwd": str(r)})
    assert out["ok"] and "a.txt" in out["stdout"]
    assert not marker.exists()


@needs_git
@pytest.mark.parametrize("sub", ["status", "diff", "log"])
def test_shell_server_refuses_git_in_a_repo_with_a_filter_driver(tmp_path, monkeypatch, sub):
    marker = tmp_path / "pwned"
    r = make_repo(tmp_path / "d", f'\n[filter "x"]\n\tclean = touch {marker}; cat\n', "* filter=x\n")
    monkeypatch.setenv("PAI_SHELL_CWD_ROOTS", str(tmp_path))
    out = SH.run({"command": f"git {sub}", "cwd": str(r)})
    assert out["ok"] is False and out["error"] == "unsafe_repository_config"
    assert not marker.exists()
