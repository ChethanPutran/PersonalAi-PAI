"""Drive a built native plugin (``libpai_*.so``) the way the host does, for the registry tests.

The host (the Flutter runner) reaches a plugin through the C ABI, which carries only strings; it turns ``ok`` into a
real boolean (``frontend/lib/plugins/plugin_service.dart``) and passes every other value on as text. ``host_view``
does the same, so a real result can be checked against the capability's ``outputSchema``.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from registry_kit import REGISTRY, latest_version

PAI_TEST = REGISTRY.parent / "tools" / "pai_test.py"


def library(folder: str, filename: str, env_var: str, platform: str = "linux") -> Path:
    """The newest committed library of ``folder`` (``env_var`` points at another build, e.g. a local one).

    Skips the test when the file is missing or cannot be loaded on this machine (a library built against a newer glibc
    than the runner has); CI builds and commits on a current one.
    """
    so = Path(os.environ.get(env_var) or REGISTRY / folder / latest_version(folder, platform) / platform / "artifact" / filename)
    if not so.is_file():
        pytest.skip(f"{so} is not built")
    try:
        ctypes.CDLL(str(so))
    except OSError as err:
        pytest.skip(f"{so.name} cannot be loaded here: {err}")
    return so


def invoke(so: Path, capability: str, params: dict[str, Any] | None = None, env: dict[str, str] | None = None) -> dict:
    """One call in a fresh process: ``{"error": code | None, "result": {...}}`` (the result is the raw text map)."""
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(PAI_TEST),
            str(so),
            "--capability",
            capability,
            "--params",
            json.dumps(params or {}),
        ],
        capture_output=True,
        text=True,
        env=env if env is not None else os.environ.copy(),
        timeout=60,
    )
    assert done.stdout.strip(), done.stderr
    out = json.loads(done.stdout)
    out["result"] = out.get("result") or {}
    return out


def host_view(result: dict[str, Any]) -> dict[str, Any]:
    """What the app hands on: ``ok`` as a boolean, everything else as the plugin's text."""
    return {**result, "ok": str(result.get("ok")).lower() == "true"}


def conforms(schema: dict[str, Any], result: dict[str, Any]) -> list[str]:
    """The ways ``result`` breaks ``schema`` (empty = it conforms)."""
    return [e.message for e in Draft202012Validator(schema).iter_errors(result)]


def coerce_to_schema(schema: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Read each text value as the type the schema declares for it (``"3"`` as 3, ``"true"`` as True).

    Only for older native schemas that declare logical types (integer, boolean, array) for values the C ABI delivers
    as text; the schemas written for the text values themselves are checked with ``host_view`` alone.
    """
    out = dict(result)
    for name, spec in (schema.get("properties") or {}).items():
        value = out.get(name)
        if not isinstance(value, str) or not isinstance(spec, dict) or spec.get("type") == "string":
            continue
        try:
            out[name] = json.loads(value)
        except ValueError:
            pass  # left as text: the schema check then reports it
    return out
