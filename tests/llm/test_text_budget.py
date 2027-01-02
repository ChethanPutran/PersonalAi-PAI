"""How much text one model call may read: what fits the model, and what it gets through in time (PAI-ORCH-047)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pai.common.enums.llm import LLMRouteName
from pai.config.models.llm import LLMContextConfig, LLMProviderConfig
from pai.llm.models import LLMMessage, LLMRequest
from pai.llm.router import LLMRouter
from pai.llm.text_budget import (
    DEFAULT_TEXT_CHARS,
    MAX_TEXT_CHARS,
    MIN_TEXT_CHARS,
    ReadingPace,
    chars_within,
    text_limit_of,
)

ROUTE = LLMRouteName.TOOL_TEXT


@pytest.mark.parametrize(
    ("seconds", "window", "pace", "chars"),
    [
        (15, None, None, DEFAULT_TEXT_CHARS),  # nothing is known about the model
        (15, 32_768, 2_000.0, 30_000),
        (30, 32_768, 1_500.0, 45_000),
        (15, 1_000_000, 50_000.0, MAX_TEXT_CHARS),  # a fast model with a big window
        (15, 32_768, 100.0, MIN_TEXT_CHARS),  # a slow one still gets something worth reading
        (15, 8_000, 2_000.0, 12_000),  # the window is smaller than what it could read in time
        (15, 4_000, 100.0, 4_000),  # and it wins over the least amount too
    ],
)
def test_the_smaller_of_what_fits_and_what_is_quick(
    seconds: float, window: int | None, pace: float | None, chars: int
) -> None:
    assert chars_within(seconds, window=window, pace=pace) == chars


def test_one_odd_call_does_not_decide() -> None:
    pace = ReadingPace()
    assert pace.of("local", "m") is None
    for seconds in (10, 10, 10, 0.5, 90):  # a cached prompt, and one that waited behind others
        pace.record("local", "m", 20_000, seconds)
    assert pace.of("local", "m") == 2_000
    assert pace.of("other", "m") is None


def test_short_prompts_say_nothing_about_reading() -> None:
    pace = ReadingPace()
    pace.record("local", "m", 400, 2.0)
    assert pace.of("local", "m") is None


def test_calls_side_by_side_say_nothing_about_the_pace() -> None:
    """The parts of a long text share the model. Counting them would make the parts of the next text smaller."""
    pace = ReadingPace()
    with pace.measured("local", "m", 30_000), pace.measured("local", "m", 30_000):
        pass
    assert pace.of("local", "m") is None
    with pace.measured("local", "m", 30_000), pace.measured("other", "m", 30_000):
        pass
    assert pace.of("local", "m") is not None and pace.of("other", "m") is not None


def test_a_call_that_failed_is_not_measured() -> None:
    pace = ReadingPace()
    with pytest.raises(ValueError, match="refused"), pace.measured("local", "m", 30_000):
        raise ValueError("refused")
    assert pace.of("local", "m") is None
    with pace.measured("local", "m", 30_000):  # and it is not in the way of the next one
        pass
    assert pace.of("local", "m") is not None


def _router(seconds: float) -> LLMRouter:
    """A router with one provider that is called ``local`` and answers at once."""

    class Provider:
        async def generate(self, _request: LLMRequest) -> SimpleNamespace:
            return SimpleNamespace(content="ok", finish_reason="stop", metadata={}, usage=None)

    router = LLMRouter(LLMProviderConfig(provider="local", model="m", base_url="http://x", max_retries=0))
    router.set_context(LLMContextConfig(text_seconds=seconds, windows={"m": 32_768}))
    router.resolve_route = lambda _route=None: SimpleNamespace(provider="local", model="m")
    router.get_provider = lambda _name: Provider()
    return router


async def test_the_router_learns_from_its_calls() -> None:
    router = _router(5)
    assert text_limit_of(router, ROUTE) == DEFAULT_TEXT_CHARS
    request = LLMRequest(messages=[LLMMessage(role="user", content="x" * 20_000)])
    await router.generate_request(request, route=ROUTE)
    assert text_limit_of(router, ROUTE) == 61_536  # it answers in no time, so only its window counts


def test_the_time_is_a_setting() -> None:
    router = _router(10)
    router._pace.record("local", "m", 20_000, 10)
    assert text_limit_of(router, ROUTE) == 20_000
    router.set_context(LLMContextConfig(text_seconds=20, windows={"m": 32_768}))  # as a settings reload does
    assert text_limit_of(router, ROUTE) == 40_000


def test_something_that_is_no_router_gets_the_default() -> None:
    assert text_limit_of(SimpleNamespace(), ROUTE) == DEFAULT_TEXT_CHARS
