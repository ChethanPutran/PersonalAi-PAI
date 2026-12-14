"""ISS-0154 / ISS-0155: a repository's own config must not make git_server run a program
(filter.*.clean, diff.*.textconv, core.fsmonitor). Control assertion: plain git DOES run the marker command."""

from __future__ import annotations

import asyncio
import shutil

import pytest
from registry_kit import control_runs_marker, load_artifact, make_repo

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
GIT = load_artifact("git_server", "git_server_plugin")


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
