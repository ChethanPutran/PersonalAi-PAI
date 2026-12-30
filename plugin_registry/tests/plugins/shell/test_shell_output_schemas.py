"""The native Shell plugin (``shell``, newest version): ``shell.exec`` runs through the C ABI, and every real result,
success and failure, fits its declared ``outputSchema`` with real types (integer ``exit_code``, boolean ``timed_out``).

Only harmless programs run, in a throw-away home folder. Any command may run (the person approved it); what is refused is
refused before anything is executed, which the tests prove by checking that no marker file appears.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, host_result, invoke, library, library_permissions
from registry_kit import latest_manifest

CAP = "shell.exec"
MANIFEST_CAP = next(c for c in latest_manifest("shell")["capabilities"] if c["id"] == CAP)
SCHEMA = MANIFEST_CAP["outputSchema"]


@pytest.fixture
def shell(tmp_path):
    so = library("shell", "libpai_shell.so", "PAI_SHELL_SO")
    (tmp_path / "home").mkdir()

    def call(params: dict, **env: str) -> dict:
        settings = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"), "LANG": "C.UTF-8", **env}
        out = invoke(so, CAP, params, settings)
        return {**host_result(out), "_error": out["error"]}

    return call, tmp_path


def fits(result: dict) -> dict:
    shown = {k: v for k, v in result.items() if k != "_error"}
    assert not conforms(SCHEMA, shown), (shown, conforms(SCHEMA, shown))
    return result


def test_the_manifest_schema_and_parameters_match_what_the_library_reads() -> None:
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["properties"]["exit_code"]["type"] == "integer" and SCHEMA["properties"]["timed_out"]["type"] == "boolean"
    props = MANIFEST_CAP["parameters"]["properties"]
    assert {"command", "timeout_sec", "cwd"} == set(props) and MANIFEST_CAP["requireConfirmation"] is True
    assert all(spec.get("description") for spec in props.values())


def test_the_library_needs_exactly_the_permission_the_app_asks_the_user_for() -> None:
    """The app checks the library's own list before every call: ``process`` there was never granted (ISS-0505)."""
    so = library("shell", "libpai_shell.so", "PAI_SHELL_SO")
    assert library_permissions(so) == set(latest_manifest("shell")["permissions"]) == {"shell"}


def test_a_command_that_succeeds_returns_its_output_and_a_zero_integer_exit_code(shell) -> None:
    call, _ = shell
    r = fits(call({"command": "echo héllo"}))
    assert r["ok"] is True and r["exit_code"] == 0 and r["stdout"] == "héllo\n" and r["stderr"] == ""


def test_a_command_that_fails_is_ok_false_with_its_exit_code(shell) -> None:
    call, tmp = shell
    r = fits(call({"command": f"ls {tmp}/no/such/folder"}))
    assert r["ok"] is False and isinstance(r["exit_code"], int) and r["exit_code"] != 0 and r["stderr"]
    assert r["_error"] and r["message"]


@pytest.mark.parametrize("name", ["timeout_sec", "timeoutSec"])  # timeoutSec: the 1.0.3 name, an alias for one version
def test_the_manifests_timeout_is_honoured_and_a_timeout_is_reported(shell, name) -> None:
    call, _ = shell
    started = time.monotonic()
    r = fits(call({"command": "sleep 20", name: 1}, PAI_SHELL_WHITELIST="sleep"))
    assert time.monotonic() - started < 10, f"{name} was ignored (ISS-0308)"
    assert r["ok"] is False and r["timed_out"] is True and r["_error"] == "timeout" and r["message"]


def test_cwd_inside_the_allowed_folders_is_where_the_command_runs(shell) -> None:
    call, tmp = shell
    (tmp / "home" / "work").mkdir()
    r = fits(call({"command": "pwd", "cwd": str(tmp / "home" / "work")}))
    assert r["ok"] is True and r["stdout"].strip() == str((tmp / "home" / "work").resolve())


@pytest.mark.parametrize(
    "command,stdout",
    [
        ("printf 'a\\nb\\n' | wc -l", "2"),
        ("mkdir -p x && cd x && basename $PWD", "x"),
        ("echo one > f; cat f", "one"),
        ("echo $(echo inner)", "inner"),
        ("echo a\necho b", "a\nb"),
        ("awk 'BEGIN { print 6 * 7 }'", "42"),
    ],
)
def test_any_command_line_runs_without_a_list(shell, command, stdout) -> None:
    call, _ = shell
    r = fits(call({"command": command}))
    assert r["ok"] is True and r["stdout"].strip() == stdout


def test_it_is_declared_high_risk_and_asks_first() -> None:
    assert MANIFEST_CAP["risk"] == "high" and MANIFEST_CAP["requireConfirmation"] is True
    assert "precondition" not in MANIFEST_CAP


@pytest.mark.parametrize(
    "command",
    ["touch MARKER", "echo hi; touch MARKER", "echo hi && touch MARKER", "echo $(touch MARKER)", "echo `touch MARKER`",
     "echo hi > MARKER", "echo hi | tee MARKER", "echo hi\ntouch MARKER"],
)
def test_the_owners_list_still_limits_the_commands(shell, command) -> None:
    call, tmp = shell
    r = fits(call({"command": command}, PAI_SHELL_WHITELIST="echo;ls"))
    assert r["ok"] is False and r["_error"] == "command_not_whitelisted" and "exit_code" not in r
    assert not (tmp / "home" / "MARKER").exists()
    assert fits(call({"command": "echo hi"}, PAI_SHELL_WHITELIST="echo;ls"))["ok"] is True


@pytest.mark.parametrize("empty", ["", " ; ;"])
def test_an_empty_list_allows_nothing(shell, empty) -> None:
    call, _ = shell
    assert call({"command": "echo hi"}, PAI_SHELL_WHITELIST=empty)["_error"] == "command_not_whitelisted"


def test_the_longest_command_an_approval_shows_runs_and_a_longer_one_does_not(shell) -> None:
    call, tmp = shell
    head = "touch MARKER; : "
    assert call({"command": head + "é" * (4001 - len(head))})["_error"] == "command_too_long"
    assert not (tmp / "home" / "MARKER").exists()
    assert call({"command": head + "é" * (4000 - len(head))})["ok"] is True


@pytest.mark.parametrize("hidden", ["\r", "\x1b[2K", "\x08", "\x7f", "\u202e", "\u2066", "\u200f"])
def test_a_command_with_characters_the_approval_cannot_show_is_refused(shell, hidden) -> None:
    call, tmp = shell
    r = fits(call({"command": f"touch MARKER {hidden}"}))
    assert r["_error"] == "command_has_hidden_characters" and r["message"]
    assert not (tmp / "home" / "MARKER").exists()


@pytest.mark.parametrize(
    "params,code",
    [
        ({}, "missing_required_param"),
        ({"command": ""}, "missing_required_param"),
        ({"command": "touch MARKER", "cwd": "/etc"}, "cwd_outside_allowed_roots"),
        ({"command": "touch MARKER", "cwd": "../../.."}, "cwd_outside_allowed_roots"),
        ({"command": ["touch", "MARKER"]}, "bad_parameter"),
        ({"command": "touch MARKER", "timeout_sec": "5"}, "bad_parameter"),
        ({"command": "touch MARKER", "timeoutSec": "5"}, "bad_parameter"),
    ],
)
def test_bad_input_is_refused_before_anything_runs(shell, params, code) -> None:
    call, tmp = shell
    r = fits(call(params))
    assert r["ok"] is False and r["_error"] == code and r["message"], r
    assert "exit_code" not in r
    assert not (tmp / "home" / "MARKER").exists() and not Path("MARKER").exists()
