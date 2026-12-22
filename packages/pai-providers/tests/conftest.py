"""Fixtures for the pai-providers tests: a manual clock and a fresh tracer per test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from providers_kit import Clock

from pai_trace.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(autouse=True)
def _fresh_tracer() -> Iterator[None]:
    previous = get_tracer()
    set_tracer(Tracer(store=None))
    yield
    set_tracer(previous)
