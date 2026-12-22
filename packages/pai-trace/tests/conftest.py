"""Fixtures for the pai-trace tests: each test starts from the package's own defaults."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from pai_trace import code_refs, sensitive
from pai_trace.tracer import Tracer, get_tracer, set_tracer


@pytest.fixture(autouse=True)
def _clean_process_state() -> Iterator[None]:
    previous_tracer = get_tracer()
    previous_roots = code_refs.code_roots()
    previous_defaults = dict(sensitive.DEFAULTS)
    sensitive.set_defaults({})
    sensitive.reset()
    yield
    set_tracer(previous_tracer if previous_tracer is not None else Tracer())
    code_refs.configure_code_roots(previous_roots)
    sensitive.set_defaults(previous_defaults)
    sensitive.reset()
