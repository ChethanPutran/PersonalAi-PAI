"""Run interface/vectors.json against the C++ plugin runtime (shared/pai_plugin_common.h) through the real C ABI v2.

Builds tests/cabi/echo_plugin.cpp with g++ (skipped when there is no compiler). Params and results are typed JSON, so
every vector runs, including the ones that carry numbers, null, nested values and binary blobs.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REG = Path(__file__).resolve().parents[1]
V = json.loads((REG / "interface/vectors.json").read_text(encoding="utf-8"))

pytestmark = pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")


@pytest.fixture(scope="module")
def driver(tmp_path_factory):
    exe = tmp_path_factory.mktemp("cabi") / "echo_plugin"
    subprocess.run(["g++", "-std=c++17", "-Wall", "-I", str(REG / "shared"), "-I", str(REG / "interface/c"),
                    str(REG / "tests/cabi/echo_plugin.cpp"), "-o", str(exe)], check=True)

    def run(capability, params):
        line = capability + "\t" + (params if isinstance(params, str) else json.dumps(params)) + "\n"
        out = subprocess.run([str(exe)], input=line, capture_output=True, text=True, check=True).stdout
        return json.loads(out.splitlines()[0])
    return run


def _same(want, got):
    """Strict JSON equality: True is not 1, 3 is not 3.0 (the whole point of ABI v2 is that types survive)."""
    if type(want) is not type(got):
        return False
    if isinstance(want, dict):
        return want.keys() == got.keys() and all(_same(want[k], got[k]) for k in want)
    if isinstance(want, list):
        return len(want) == len(got) and all(_same(a, b) for a, b in zip(want, got))
    return want == got


def _matches(expected, got):
    return all(k in got and _same(v, got[k]) for k, v in expected.items())


@pytest.mark.parametrize("case", V["cases"], ids=lambda c: c["name"])
def test_vector(driver, case):
    r = driver(case["capability"], case["params"])
    res = r["result"]
    assert r["abi"] == 2
    assert _matches(case["expect"], res), res
    assert isinstance(res["ok"], bool)
    if case["expect"]["ok"] is False:
        assert r["rc"] == 1
        assert res.get("message"), "every failure needs a message"
        assert re.fullmatch(r"[a-z][a-z0-9_]*", res["error"]), res["error"]
    else:
        assert r["rc"] == 0
    if "blobs" in case:
        got = [(b["name"], b["mime_type"], bytes.fromhex(b["hex"])) for b in r["blobs"]]
        want = [(b["name"], b["mime_type"], b["text"].encode() if "text" in b else bytes(b["bytes"])) for b in case["blobs"]]
        assert got == want


def test_rich_failure_keeps_plugin_fields(driver):
    res = driver("contract.fail", {})["result"]
    assert res["hint"] == "this capability exists to test errors"


def test_exception_becomes_device_error(driver):
    r = driver("contract.throw", {})
    assert r["rc"] == 1 and r["result"]["error"] == "device_error" and r["result"]["message"] == "boom"


@pytest.mark.parametrize("raw", ["not json", "[1,2]", "5", "null"])
def test_params_must_be_one_object(driver, raw):
    r = driver("contract.echo", raw)
    assert r["rc"] == 1 and r["result"]["error"] == "bad_parameter"


def test_empty_params_are_an_empty_object(driver):
    r = driver("contract.echo", "")
    assert r["result"]["error"] == "bad_parameter" and "text" in r["result"]["message"]
