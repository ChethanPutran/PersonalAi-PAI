"""The Linux app's real plugin loader (frontend/linux/runner/agent/plugins) against ABI 2 libraries.

Builds the runner's dynamic_loader.cc and blob_store.cc into a small host with g++ and glib (skipped when either is
missing). Covers: typed results, blobs stored as private files and replaced by descriptors, the size cap, and the
`abi_unsupported` refusal of a library without the version symbol (an ABI 1 library) or with another version.
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REG = Path(__file__).resolve().parents[1]
ROOT = REG.parent
RUNNER = ROOT / "frontend/linux/runner"

pytestmark = pytest.mark.skipif(
    shutil.which("g++") is None or shutil.which("pkg-config") is None
    or subprocess.run(["pkg-config", "--exists", "glib-2.0"]).returncode != 0,
    reason="g++ or glib-2.0 not installed",
)


def _glib():
    return subprocess.run(["pkg-config", "--cflags", "--libs", "glib-2.0"], capture_output=True, text=True,
                          check=True).stdout.split()


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    d = tmp_path_factory.mktemp("loader")
    flags = ["-std=c++17", "-Wall", "-I", str(REG / "shared"), "-I", str(REG / "interface/c"),
             "-I", str(REG / "shared/third_party"), "-I", str(RUNNER)]
    subprocess.run(["g++", *flags, "-shared", "-fPIC", str(REG / "tests/cabi/echo_plugin.cpp"), "-o", str(d / "v2.so")], check=True)
    (d / "v1.cc").write_text('extern "C" int pai_plugin_module_create() { return 0; }\n'
                             'extern "C" void pai_plugin_module_destroy(void*) {}\n')
    subprocess.run(["g++", "-shared", "-fPIC", str(d / "v1.cc"), "-o", str(d / "v1.so")], check=True)
    (d / "v3.cc").write_text('extern "C" int pai_plugin_abi_version() { return 3; }\n')
    subprocess.run(["g++", "-shared", "-fPIC", str(d / "v3.cc"), "-o", str(d / "v3.so")], check=True)
    host = d / "host"
    subprocess.run(["g++", *flags, str(REG / "tests/cabi/loader_host.cc"), str(RUNNER / "agent/plugins/dynamic_loader.cc"),
                    str(RUNNER / "agent/plugins/blob_store.cc"), "-o", str(host), "-ldl", *_glib()], check=True)

    def run(lib, capability="contract.echo", params=None, blob_dir=None):
        out = subprocess.run([str(host), str(d / lib), str(blob_dir or d / "blobs"), capability, json.dumps(params or {})],
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out.splitlines()[0])
    return run


def test_typed_result_passes_through(built):
    r = built("v2.so", "contract.sum", {"a": 2, "b": 3})
    assert r["sum"] == 5 and type(r["sum"]) is int and r["ok"] is True and r["big"] == 9007199254740993


def test_failure_keeps_its_fields(built):
    r = built("v2.so", "contract.fail")
    assert r["ok"] is False and r["error"] == "device_error" and r["hint"]


def test_blob_is_stored_and_described(built, tmp_path):
    r = built("v2.so", "contract.blob", {"text": "hello"}, blob_dir=tmp_path / "b")
    d = r["data"]
    assert r["ok"] is True and d["blob"] == "payload" and d["mime_type"] == "text/plain" and d["size"] == 5
    assert d["sha256"] == hashlib.sha256(b"hello").hexdigest()
    p = Path(d["path"])
    assert p.read_bytes() == b"hello" and p.suffix == ".txt" and p.parent == tmp_path / "b"
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600 and stat.S_IMODE(os.stat(p.parent).st_mode) == 0o700


def test_oversized_blob_is_refused(built, tmp_path):
    r = built("v2.so", "contract.blob", {"size": 9000000}, blob_dir=tmp_path / "b")
    assert r["ok"] is False and r["error"] == "blob_too_large"
    assert not list((tmp_path / "b").glob("blob_*"))


def test_library_without_the_version_symbol_is_refused(built):
    err = built("v1.so")["load_error"]
    assert err.startswith("abi_unsupported: ") and "older plugin interface" in err


def test_library_with_another_version_is_refused(built):
    assert "ABI 3" in built("v3.so")["load_error"]
