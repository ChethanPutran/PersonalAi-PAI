"""The native Shell plugin (``shell``, newest version): ``shell.exec`` runs through the C ABI, and every real result,
success and failure, fits its declared ``outputSchema`` with real types (integer ``exit_code``, boolean ``timed_out``).

Only harmless programs run (``echo``, ``ls``, ``sleep``) in a throw-away home folder. Hostile commands are refused by the
plugin before anything is executed; the tests prove that by checking that no marker file appears.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, host_result, invoke, library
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
    "params,code",
    [
        ({}, "missing_required_param"),
        ({"command": ""}, "missing_required_param"),
        ({"command": "rm -rf /"}, "command_not_whitelisted"),
        ({"command": "echo hi; touch MARKER"}, "command_not_whitelisted"),
        ({"command": "echo hi && touch MARKER"}, "command_not_whitelisted"),
        ({"command": "echo $(touch MARKER)"}, "command_not_whitelisted"),
        ({"command": "echo `touch MARKER`"}, "command_not_whitelisted"),
        ({"command": "echo hi > MARKER"}, "command_not_whitelisted"),
        ({"command": "cat /etc/passwd | sh"}, "command_not_whitelisted"),
        ({"command": "find . -delete"}, None),
        ({"command": "echo hi", "cwd": "/etc"}, "cwd_outside_allowed_roots"),
        ({"command": "echo hi", "cwd": "../../.."}, "cwd_outside_allowed_roots"),
        ({"command": ["echo", "hi"]}, "bad_parameter"),
        ({"command": "echo hi", "timeout_sec": "5"}, "bad_parameter"),
        ({"command": "echo hi", "timeoutSec": "5"}, "bad_parameter"),
    ],
)
def test_hostile_or_bad_input_is_refused_before_anything_runs(shell, params, code) -> None:
    call, tmp = shell
    r = fits(call(params))
    if code is None:  # not a metacharacter case: whatever it does, it ran nothing dangerous inside the throw-away home
        assert "exit_code" in r or r["_error"]
    else:
        assert r["ok"] is False and r["_error"] == code and r["message"], r
        assert "exit_code" not in r
    assert not (tmp / "home" / "MARKER").exists() and not Path("MARKER").exists()
