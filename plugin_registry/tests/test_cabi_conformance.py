"""Run interface/vectors.json against the C++ plugin runtime (shared/pai_plugin_common.h) through the real C ABI.

Builds tests/cabi/echo_plugin.cpp with g++ (skipped when there is no compiler). The C ABI v1 carries only string
values, so vector cases marked "typed": true (they need a non-string value) are skipped here until ABI v2.
"""
import json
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
        line = "\t".join([capability] + [f"{k}={v}" for k, v in params.items()]) + "\n"
        out = subprocess.run([str(exe)], input=line, capture_output=True, text=True, check=True).stdout
        return json.loads(out.splitlines()[0])
    return run


def _matches(expected, got):
    for k, v in expected.items():
        want = "true" if v is True else "false" if v is False else str(v)
        if got.get(k) != want:
            return False
    return True


CASES = [c for c in V["cases"] if not c.get("typed")]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_vector(driver, case):
    r = driver(case["capability"], {k: v for k, v in case["params"].items()})
    res = r["result"]
    assert _matches(case["expect"], res), res
    if case["expect"]["ok"] is False:
        assert r["rc"] == 1 and r["err"] == res["error"]       # failure: rc=1, err = the code, detail in the map
        assert res.get("message"), "every failure needs a message"
        import re
        assert re.fullmatch(r"[a-z][a-z0-9_]*", res["error"]), res["error"]
    else:
        assert r["rc"] == 0


def test_rich_failure_keeps_plugin_fields(driver):
    res = driver("contract.fail", {})["result"]
    assert res["hint"] == "this capability exists to test errors"


def test_exception_becomes_device_error(driver):
    r = driver("contract.throw", {})
    assert r["rc"] == 1 and r["result"]["error"] == "device_error" and r["result"]["message"] == "boom"
