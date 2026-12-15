"""shell_server: whitelisted commands on a server device, run without a shell."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

PLUGIN = (
    Path(__file__).resolve().parents[3]
    / "plugins/shell_server/1.0.2/linux/artifact/shell_server_plugin.py"
)
spec = importlib.util.spec_from_file_location("shell_server_under_test", PLUGIN)
SH = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SH)


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.delenv("PAI_SHELL_WHITELIST", raising=False)
    monkeypatch.setenv("PAI_SHELL_DEFAULT_CWD", str(tmp_path))
    monkeypatch.setenv("PAI_SHELL_CWD_ROOTS", str(tmp_path))


def call(**p):
    return asyncio.run(SH.create_plugin().invoke("shell.exec", p))


def test_a_whitelisted_command_runs_in_the_default_folder(tmp_path):
    (tmp_path / "a.txt").write_text("hello\n")
    out = call(command="ls")
    assert out["ok"] and "a.txt" in out["stdout"] and out["exit_code"] == 0
    assert call(command="cat a.txt")["stdout"] == "hello\n"


@pytest.mark.parametrize(
    "cmd",
    ["ls; id", "ls | cat", "ls && id", "echo $HOME", "echo `id`", "ls > x", "ls\nid", "rm -rf x", "cp a b", "lsof"],
)
def test_metacharacters_and_unlisted_commands_are_refused(cmd):
    out = call(command=cmd)
    assert not out["ok"] and out["error"] == "command_not_whitelisted"


@pytest.mark.parametrize("cmd", ["find . -delete", "find . -exec id", "git log --output=x"])
def test_options_that_change_things_are_refused(cmd):
    assert call(command=cmd)["error"] == "option_not_allowed"


def test_the_whitelist_env_replaces_the_default(monkeypatch):
    monkeypatch.setenv("PAI_SHELL_WHITELIST", "echo")
    assert call(command="echo hi")["stdout"] == "hi\n"
    assert call(command="ls")["error"] == "command_not_whitelisted"


def test_cwd_must_be_inside_the_allowed_folders(tmp_path):
    (tmp_path / "sub").mkdir()
    assert call(command="pwd", cwd=str(tmp_path / "sub"))["stdout"].strip() == str((tmp_path / "sub").resolve())
    assert call(command="pwd", cwd="/etc")["error"] == "cwd_outside_allowed_roots"
    assert call(command="pwd", cwd=str(tmp_path / ".." / ".."))["error"] == "cwd_outside_allowed_roots"


def test_failure_timeout_and_missing_program(monkeypatch):
    assert call(command="ls /definitely/not/here")["error"] == "command_failed"
    monkeypatch.setenv("PAI_SHELL_WHITELIST", "sleep;nosuchprogram")
    out = call(command="sleep 5", timeout_sec=1)
    assert out["error"] == "timeout" and out["timed_out"] is True
    assert call(command="nosuchprogram")["error"] == "command_not_found"


def test_secrets_in_output_are_blanked(tmp_path):
    (tmp_path / "env.txt").write_text("API_KEY=abcd1234\nAuthorization: Bearer tok_abcdefghijkl\n")
    out = call(command="cat env.txt")["stdout"]
    assert "abcd1234" not in out and "tok_abcdefghijkl" not in out and "API_KEY=***" in out


def test_the_manifest_whitelist_matches_the_code():
    import json

    m = json.loads((PLUGIN.parents[1] / "manifest.json").read_text())
    assert m["id"] == "shell_server" and m["deviceTypes"] == ["server"] and m["permissions"] == ["shell"]
    assert set(m["metadata"]["allowedPrefixes"]) == set(SH.DEFAULT_WHITELIST)
    assert m["capabilities"][0]["requireConfirmation"] is True


def test_the_result_follows_the_shared_shell_contract(tmp_path):
    """shell.exec 1.0.2 (PAI-ORCH-034 4.7): timed_out, command and cwd on every run, as the desktop plugin returns."""
    out = call(command="ls", timeout_sec=5)
    assert out["ok"] and out["timed_out"] is False and out["command"] == "ls" and out["cwd"] == str(tmp_path)
    assert out["exit_code"] == 0 and isinstance(out["stdout"], str) and isinstance(out["stderr"], str)
    # The older camelCase name is still read.
    assert call(command="ls", timeoutSec=5)["ok"]
