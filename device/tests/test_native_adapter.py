"""The device agent's NativePluginAdapter against real ABI 2 libraries (built with g++ from the registry's test plugin)."""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from pai_device.blobs import BlobStore
from pai_device.plugins import NativePluginAdapter, PluginAbiError, pick_adapter

REPO = Path(__file__).resolve().parents[2]
ECHO = REPO / "plugin_registry/tests/cabi/echo_plugin.cpp"

pytestmark = pytest.mark.skipif(
    shutil.which("g++") is None or not ECHO.is_file(), reason="g++ or the registry is not available"
)


@pytest.fixture(scope="module")
def libs(tmp_path_factory):
    d = tmp_path_factory.mktemp("native")
    reg = REPO / "plugin_registry"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-shared",
            "-fPIC",
            "-I",
            str(reg / "shared"),
            "-I",
            str(reg / "interface/c"),
            str(ECHO),
            "-o",
            str(d / "v2.so"),
        ],
        check=True,
    )
    (d / "v1.cc").write_text('extern "C" void* pai_plugin_module_create() { return 0; }\n')
    subprocess.run(["g++", "-shared", "-fPIC", str(d / "v1.cc"), "-o", str(d / "v1.so")], check=True)
    (d / "v3.cc").write_text('extern "C" int pai_plugin_abi_version() { return 3; }\n')
    subprocess.run(["g++", "-shared", "-fPIC", str(d / "v3.cc"), "-o", str(d / "v3.so")], check=True)
    return d


def started(lib: Path, blobs: Path | None):
    a = NativePluginAdapter(BlobStore(blobs) if blobs else None)
    asyncio.run(a.start({"id": "contract"}, lib, {}))
    return a


def call(a, cap, params=None):
    return asyncio.run(a.invoke(cap, params or {}))


def test_pick_adapter_is_native_for_a_library(tmp_path):
    assert isinstance(pick_adapter(Path("libpai_x.so"), None), NativePluginAdapter)


def test_describe(libs):
    d = started(libs / "v2.so", None).describe()
    assert d["name"] == "contract" and d["abi_version"] == 2 and "contract.echo" in d["capabilities"]


def test_typed_values_round_trip(libs):
    a = started(libs / "v2.so", None)
    value = {"n": 3, "f": 1.5, "yes": True, "nothing": None, "list": [1, "a"], "nested": {"a": {"b": 2}}}
    r = call(a, "contract.typed", {"value": value})
    assert r["ok"] is True and r["value"] == value
    assert type(r["value"]["n"]) is int and type(r["value"]["yes"]) is bool
    s = call(a, "contract.sum", {"a": 2, "b": 3})
    assert s["sum"] == 5 and s["big"] == 9007199254740993


def test_failures_carry_code_message_and_extras(libs):
    a = started(libs / "v2.so", None)
    r = call(a, "contract.fail")
    assert r["ok"] is False and r["error"] == "device_error" and r["message"] and r["hint"]
    assert call(a, "contract.nope")["error"] == "unknown_capability"
    assert call(a, "contract.echo", {"text": 5})["error"] == "bad_parameter"
    assert call(a, "contract.throw")["message"] == "boom"


def test_blob_becomes_a_file_with_a_descriptor(libs, tmp_path):
    a = started(libs / "v2.so", tmp_path / "blobs")
    r = call(a, "contract.blob", {"bytes": [0, 255, 10, 128]})
    d = r["data"]
    assert r["ok"] is True and d["blob"] == "payload" and d["size"] == 4
    assert Path(d["path"]).read_bytes() == bytes([0, 255, 10, 128])
    assert "$blob" not in json.dumps(r)


def test_blob_without_a_folder_is_refused(libs):
    r = call(started(libs / "v2.so", None), "contract.blob", {"text": "x"})
    assert r["ok"] is False and r["error"] == "device_error"


def test_blob_over_the_cap_is_refused_and_nothing_stored(libs, tmp_path):
    a = started(libs / "v2.so", tmp_path / "blobs")
    r = call(a, "contract.blob", {"size": 9000000})
    assert r["ok"] is False and r["error"] == "blob_too_large"
    assert not list((tmp_path / "blobs").glob("blob_*"))


def test_dangling_blob_reference_is_a_device_error(libs, tmp_path):
    r = call(started(libs / "v2.so", tmp_path / "blobs"), "contract.blob", {"dangling": True})
    assert r["ok"] is False and r["error"] == "device_error"


@pytest.mark.parametrize("lib", ["v1.so", "v3.so"])
def test_a_library_that_is_not_abi_2_is_refused(libs, lib):
    a = NativePluginAdapter()
    with pytest.raises(PluginAbiError) as e:
        asyncio.run(a.start({"id": "old"}, libs / lib, {}))
    assert e.value.code == "abi_unsupported" and "abi_unsupported" in str(e.value)


def test_invoke_before_start_raises():
    with pytest.raises(RuntimeError):
        asyncio.run(NativePluginAdapter().invoke("x", {}))
