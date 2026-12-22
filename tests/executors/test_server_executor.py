"""ServerExecutor never reports success for something it did not run."""

from __future__ import annotations

import pytest

from pai.executors.server import ServerExecutor


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "task",
    [
        {"type": "one_shot", "capability": "mystery.thing"},
        {"type": "one_shot", "capability": "browser.navigate", "plugin": "browser_linux"},  # a device plugin, not ours
    ],
)
async def test_a_capability_with_no_handler_fails_instead_of_faking_success(task):
    ex = ServerExecutor(device_manager=None)
    await ex.start()
    r = await ex.execute_task(task)
    assert r["status"] == "failed"
    assert "no_handler_for_capability" in r["error"] and task["capability"] in r["error"]
    assert r["retryable"] is False


class _Llm:
    def __init__(self, error=None):
        self.error, self.calls = error, 0

    async def complete(self, prompt, **kw):
        self.calls += 1
        if self.error:
            raise self.error
        return "ok"


async def _run(llm, task):
    ex = ServerExecutor(device_manager=None, llm_service=llm)
    await ex.start()
    return await ex.execute_task(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm,params",
    [
        (_Llm(), {}),  # no prompt: the same call can never work
        (None, {"prompt": "hi"}),  # no LLM service wired
    ],
)
async def test_a_deterministic_failure_is_not_retryable(llm, params):
    r = await _run(llm, {"type": "llm_reason", "capability": "llm_reason", "parameters": params})
    assert r["status"] == "failed" and r["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimeoutError("provider timed out"), ConnectionError("reset")])
async def test_a_transient_model_failure_stays_retryable(error):
    r = await _run(_Llm(error), {"type": "llm_reason", "capability": "llm_reason", "parameters": {"prompt": "hi"}})
    assert r["status"] == "failed" and r.get("retryable", True) is True


@pytest.mark.asyncio
async def test_search_is_not_faked_as_an_empty_success():
    r = await _run(None, {"type": "search", "capability": "search", "parameters": {"query": "cats"}})
    assert r["status"] == "failed" and r["retryable"] is False
    assert "web_search" in r["error"]  # points at the plugin that really searches


@pytest.mark.asyncio
async def test_a_missing_task_type_is_not_retryable():
    r = await _run(None, {"capability": "x"})
    assert r["status"] == "failed" and r["retryable"] is False


@pytest.mark.asyncio
async def test_dispatch_follows_the_capability_not_the_task_type():
    """ISS-0109: TaskManager hands over type="one_shot"; the handler must still be found by capability."""
    llm = _Llm()
    r = await _run(llm, {"type": "one_shot", "capability": "llm_reason", "parameters": {"prompt": "hi"}})
    assert r["status"] == "success" and r["result"] == {"response": "ok"} and llm.calls == 1
    s = await _run(None, {"type": "one_shot", "capability": "search", "parameters": {"query": "cats"}})
    assert s["status"] == "failed" and "web_search" in s["error"]  # reached the handler, not no_handler
