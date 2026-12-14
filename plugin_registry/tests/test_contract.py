"""Run the language-neutral conformance vectors against the Python reference plugin."""
import json
import sys
from pathlib import Path

import pytest

IFACE = Path(__file__).resolve().parents[1] / "interface"
sys.path.insert(0, str(IFACE / "python"))
from reference_plugin import EchoPlugin  # noqa: E402

V = json.loads((IFACE / "vectors.json").read_text(encoding="utf-8"))


def _subset(expected, actual):
    """Every key in `expected` must match in `actual` (extra keys in actual, e.g. message/hint, are fine)."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is type(actual) and expected == actual   # True is not 1
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and _subset(v, actual[k]) for k, v in expected.items())
    return expected == actual


@pytest.fixture
def plugin():
    p = EchoPlugin({})
    yield p
    p.shutdown()


def test_describe(plugin):
    assert plugin.describe() == V["describe"]


@pytest.mark.parametrize("case", V["cases"], ids=lambda c: c["name"])
def test_invoke(plugin, case):
    if case.get("scope") == "native":
        pytest.skip("blobs and byte-level checks exist only in the C ABI")
    result = plugin.invoke(case["capability"], case["params"])
    assert _subset(case["expect"], result), result
    assert isinstance(result.get("ok"), bool)


def test_request_permissions_default(plugin):
    assert _subset(V["permissions"]["expect"], plugin.request_permissions(V["permissions"]["request"]))
