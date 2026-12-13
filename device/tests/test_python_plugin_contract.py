"""A Python plugin's results follow the plugin contract (plugin_registry/interface/CONTRACT.md):
ok on every result, a snake_case `error` + `message` on every failure, and no exception crosses the boundary."""

import asyncio
import re

import pytest

from pai_device.plugins import PythonPluginAdapter, contract_failure, contract_result

CODE = re.compile(r"[a-z][a-z0-9_]*")


class Boom:
    def invoke(self, capability, parameters):
        if capability == "x.key":
            return {"url": parameters["url"]}  # KeyError when the parameter is missing
        if capability == "x.raise":
            raise RuntimeError("kaboom")
        if capability == "x.bad":
            return {"ok": False}
        if capability == "x.plain":
            return {"value": 1}
        return {"ok": False, "error": "unknown_capability", "message": "no"}


def run(cap, params=None):
    a = PythonPluginAdapter()
    a._plugin = Boom()
    return asyncio.run(a.invoke(cap, params or {}))


def test_missing_parameter():
    r = run("x.key")
    assert r["ok"] is False and r["error"] == "missing_required_param" and "url" in r["message"]


def test_exception_becomes_device_error():
    r = run("x.raise")
    assert r == {"ok": False, "error": "device_error", "message": "kaboom"}


def test_failure_without_code_gets_one():
    r = run("x.bad")
    assert r["ok"] is False and CODE.fullmatch(r["error"]) and r["message"]


def test_success_gets_ok():
    assert run("x.plain") == {"ok": True, "value": 1}


def test_cancellation_is_not_swallowed():
    class Slow:
        async def invoke(self, c, p):
            raise asyncio.CancelledError()

    a = PythonPluginAdapter()
    a._plugin = Slow()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(a.invoke("x", {}))


def test_helpers():
    assert contract_failure("a_b", "m", "h") == {"ok": False, "error": "a_b", "message": "m", "hint": "h"}
    assert contract_result("not a dict") == "not a dict"


def test_a_synchronous_invoke_runs_off_the_event_loop():
    """A blocking sync ``invoke`` must not freeze the loop (heartbeats, cancel frames, other tasks)."""
    import threading
    import time

    seen = {}

    class Blocking:
        def invoke(self, c, p):
            seen["thread"] = threading.current_thread()
            time.sleep(0.3)
            return {"ok": True}

    async def go():
        a = PythonPluginAdapter()
        a._plugin = Blocking()
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        t = asyncio.create_task(ticker())
        r = await a.invoke("x", {})
        t.cancel()
        return r, ticks

    r, ticks = asyncio.run(go())
    assert r == {"ok": True}
    assert seen["thread"] is not threading.main_thread()
    assert ticks >= 5, "the loop was blocked while the plugin ran"


def test_a_synchronous_invoke_can_be_cut_off_by_a_time_limit():
    import time

    class Blocking:
        def invoke(self, c, p):
            time.sleep(0.5)
            return {"ok": True}

    async def go():
        a = PythonPluginAdapter()
        a._plugin = Blocking()
        t0 = time.perf_counter()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await a.invoke("x", {})
        return time.perf_counter() - t0

    assert asyncio.run(go()) < 0.4
