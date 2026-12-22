"""git_server: a trailing newline does not pass the ref pattern (ISS-0167)."""

import asyncio

import pytest
from registry_kit import load_artifact

GIT = load_artifact("git_server", "git_server_plugin")


def test_a_ref_must_match_in_full():
    assert GIT._ref("main") == "main"
    with pytest.raises(GIT._Refused):
        GIT._ref("main\n")


def test_a_log_with_a_newline_ref_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_GIT_ROOTS", str(tmp_path))
    out = asyncio.run(GIT.create_plugin({}).invoke("git.show", {"repo": str(tmp_path), "ref": "HEAD\n"}))
    assert out["ok"] is False


def test_every_capability_answers_hostile_input_with_a_refusal_not_an_exception(tmp_path, monkeypatch):
    monkeypatch.setenv("PAI_GIT_ROOTS", str(tmp_path))
    plugin = GIT.create_plugin({})
    for cap in ("git.status", "git.log", "git.diff", "git.show", "git.branch"):
        out = asyncio.run(plugin.invoke(cap, {"repo": "/nonexistent/\n", "ref": "HEAD\n"}))
        assert out["ok"] is False, cap
