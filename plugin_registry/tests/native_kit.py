"""Drive a built native plugin (``libpai_*.so``) the way the host does, for the registry tests.

The plugin C ABI v2 returns typed JSON (real numbers, booleans, lists) plus blobs, exactly what the backend receives, so a
real result is checked against the capability's ``outputSchema`` as it is: no text coercion.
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


def invoke(
    so: Path,
    capability: str,
    params: dict[str, Any] | None = None,
    env: dict[str, str] | None = None,
    blob_dir: Path | None = None,
) -> dict:
    """One call in a fresh process: ``{"rc", "error": code | None, "result": {...typed...}, "blobs": [meta]}``.

    With ``blob_dir`` each returned blob's bytes are written there as ``<name>.bin``.
    """
    cmd = [sys.executable, "-I", str(PAI_TEST), str(so), "--capability", capability, "--params", json.dumps(params or {})]
    if blob_dir is not None:
        cmd += ["--blob-dir", str(blob_dir)]
    done = subprocess.run(
        cmd, capture_output=True, text=True, env=env if env is not None else os.environ.copy(), timeout=60
    )
    assert done.stdout.strip(), done.stderr
    out = json.loads(done.stdout)
    out["result"] = out.get("result") or {}
    return out


def conforms(schema: dict[str, Any], result: dict[str, Any]) -> list[str]:
    """The ways ``result`` breaks ``schema`` (empty = it conforms)."""
    return [e.message for e in Draft202012Validator(schema).iter_errors(result)]
