"""ISS-0154 / ISS-0155: a repository's own config must not make shell_server run a program
(filter.*.clean, diff.*.textconv, core.fsmonitor). Control assertion: plain git DOES run the marker command."""

from __future__ import annotations

import shutil

import pytest
from registry_kit import control_runs_marker, load_artifact, make_repo

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
SH = load_artifact("shell_server", "shell_server_plugin")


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
