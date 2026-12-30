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
import tempfile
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

    Each returned blob's bytes are written to ``blob_dir`` (default: a fresh temporary folder) as ``<name>.bin`` and the
    folder is reported as ``out["blob_dir"]``; ``host_result`` turns ``{"$blob": name}`` references into descriptors.
    """
    blob_dir = blob_dir or Path(tempfile.mkdtemp(prefix="pai_blobs_"))
    cmd = [sys.executable, "-I", str(PAI_TEST), str(so), "--capability", capability, "--params", json.dumps(params or {})]
    cmd += ["--blob-dir", str(blob_dir)]
    done = subprocess.run(
        cmd, capture_output=True, text=True, env=env if env is not None else os.environ.copy(), timeout=60
    )
    assert done.stdout.strip(), done.stderr
    out = json.loads(done.stdout)
    out["result"] = out.get("result") or {}
    out["blob_dir"] = str(blob_dir)
    return out


_NameList = ctypes.CFUNCTYPE(ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_size_t))


class _ModuleHead(ctypes.Structure):
    """The first fields of ``pai_plugin_module_t`` (pai_plugin_abi.h), up to the one read here."""

    _fields_ = [
        ("abi_version", ctypes.c_int),
        ("name", ctypes.CFUNCTYPE(ctypes.c_char_p)),
        ("capabilities", _NameList),
        ("permissions", _NameList),
    ]


def library_permissions(artifact: Path) -> set[str]:
    """What the library itself says it needs (``pai_plugin_module_t.permissions``)."""
    lib = ctypes.CDLL(str(artifact))
    lib.pai_plugin_module_create.restype = ctypes.POINTER(_ModuleHead)
    count = ctypes.c_size_t(0)
    names = lib.pai_plugin_module_create().contents.permissions(ctypes.byref(count))
    return {names[i].decode() for i in range(count.value)}


def host_result(out: dict) -> dict:
    """The result as the backend receives it: each ``{"$blob": name}`` becomes the descriptor the device stores
    (``{"blob", "mime_type", "size", "sha256", "path"}``, the path being the ``<name>.bin`` file of this run)."""
    meta = {b["name"]: b for b in out.get("blobs", [])}

    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            if set(value) == {"$blob"}:
                b = meta[value["$blob"]]
                return {
                    "blob": b["name"],
                    "mime_type": b["mime_type"],
                    "size": b["size"],
                    "sha256": b["sha256"],
                    "path": str(Path(out["blob_dir"]) / f"{b['name']}.bin"),
                }
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value

    return walk(out["result"])


def conforms(schema: dict[str, Any], result: dict[str, Any]) -> list[str]:
    """The ways ``result`` breaks ``schema`` (empty = it conforms)."""
    return [e.message for e in Draft202012Validator(schema).iter_errors(result)]
