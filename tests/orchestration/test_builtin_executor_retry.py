"""A built-in that fails for a reason that will not change must say so, so the task manager does not retry it."""

from types import SimpleNamespace as NS

import pytest

from pai.executors.builtin import BuiltinExecutor
from pai.orchestration.builtin_capabilities import BuiltinCapability, BuiltinCapabilityRegistry


def _executor(exc: Exception) -> BuiltinExecutor:
    async def handler(params, **_):
        raise exc

    reg = BuiltinCapabilityRegistry()
    reg.register(BuiltinCapability(id="x.fail", description="d", parameters={"type": "object"}, handler=handler))
    return BuiltinExecutor(reg)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc,retryable",
    [
        (PermissionError("denied"), False),  # a denial is final: retrying only makes the user wait out the backoff
        (ValueError("bad input"), False),
        (KeyError("missing"), False),
        (RuntimeError("flaky"), True),  # anything else may be transient
    ],
)
async def test_retryable_flag(exc, retryable):
    out = await _executor(exc).execute_task(NS(capability="x.fail", parameters={}, user_id="u", id="t1"))
    assert out["status"] == "failed" and out["retryable"] is retryable
