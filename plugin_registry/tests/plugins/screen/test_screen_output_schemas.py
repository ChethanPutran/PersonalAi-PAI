"""The native Screen plugin (``screen``, newest version): ``screen.capture`` is called through the C ABI, success and
failure, and every real result must fit its declared ``outputSchema`` with real types (integer width and height).

The library runs in a process whose PATH holds only a stub ``grim`` that copies a tiny PNG, so no real screen is
captured and no desktop dialog opens (``PAI_SCREEN_BACKEND=cli``). The folder-level behaviour (portal, consent, roots) is
covered by the version's own tests in ``plugins/screen/<version>/linux/tests``.
"""

from __future__ import annotations

import os
import stat
import struct
import zlib
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from native_kit import conforms, host_result, invoke, library
from registry_kit import latest_manifest

CAP = "screen.capture"
SCHEMA = next(c["outputSchema"] for c in latest_manifest("screen")["capabilities"] if c["id"] == CAP)


def tiny_png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


@pytest.fixture
def desk(tmp_path):
    so = library("screen", "libpai_screen.so", "PAI_SCREEN_SO")
    (tmp_path / "bin").mkdir()
    (tmp_path / "shots").mkdir()
    (tmp_path / "stub.png").write_bytes(tiny_png(5, 4))
    grim = tmp_path / "bin" / "grim"
    grim.write_text('#!/bin/sh\n/bin/cp "$PAI_STUB_PNG" "$1"\n')
    grim.chmod(grim.stat().st_mode | stat.S_IXUSR)

    def call(params: dict, **env: str) -> dict:
        settings = {
            "PATH": str(tmp_path / "bin"),
            "HOME": str(tmp_path),
            "XDG_RUNTIME_DIR": str(tmp_path),
            "XDG_SESSION_TYPE": "wayland",
            "PAI_SCREEN_BACKEND": "cli",
            "PAI_SCREEN_CONSENT": "1",
            "PAI_SCREEN_OUTPUT_ROOTS": str(tmp_path),
            "PAI_STUB_PNG": str(tmp_path / "stub.png"),
            **env,
        }
        out = invoke(so, CAP, params, settings)
        return {**host_result(out), "_error": out["error"]}

    return call, tmp_path


def fits(result: dict) -> dict:
    shown = {k: v for k, v in result.items() if k != "_error"}
    assert not conforms(SCHEMA, shown), (shown, conforms(SCHEMA, shown))
    return result


def test_the_schema_is_a_valid_object_schema_with_integer_dimensions() -> None:
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["properties"]["width"]["type"] == "integer" and SCHEMA["properties"]["height"]["type"] == "integer"


def test_a_capture_returns_a_private_png_and_integer_dimensions(desk) -> None:
    call, tmp = desk
    target = tmp / "shots" / "a.png"
    r = fits(call({"outputPath": str(target)}))
    assert r["ok"] is True and r["tool"] == "grim" and (r["width"], r["height"]) == (5, 4)
    assert Path(r["path"]) == target and stat.S_IMODE(os.stat(target).st_mode) == 0o600


@pytest.mark.parametrize(
    "params,env,code",
    [
        ({"outputPath": "{shots}/a.png"}, {"PAI_SCREEN_CONSENT": "0"}, "screen_capture_not_consented"),
        ({"outputPath": "/etc/pai_must_not_exist.png"}, {}, "output_path_outside_allowed_roots"),
        ({"outputPath": "{shots}/../../etc/x.png"}, {}, "output_path_outside_allowed_roots"),
        ({"outputPath": "{shots}/a.png"}, {"PAI_SCREEN_BACKEND": "telepathy"}, "invalid_backend"),
        ({"outputPath": "{shots}/a.png"}, {"PATH": "/nonexistent"}, "no_screen_tool_available"),
        ({"outputPath": 7}, {}, "bad_parameter"),
    ],
)
def test_every_refusal_is_a_snake_case_code_with_a_message_and_fits_the_schema(desk, params, env, code) -> None:
    call, tmp = desk
    params = {k: (v.format(shots=tmp / "shots") if isinstance(v, str) else v) for k, v in params.items()}
    r = fits(call(params, **env))
    assert r["ok"] is False and r["_error"] == code and r["message"], r
    assert not Path("/etc/pai_must_not_exist.png").exists()


def test_a_tool_that_writes_no_png_is_reported_not_returned(desk) -> None:
    call, tmp = desk
    (tmp / "stub.png").write_bytes(b"not a png")
    r = fits(call({"outputPath": str(tmp / "shots" / "b.png")}))
    assert r["ok"] is False and r["_error"] == "capture_invalid" and r["message"]
