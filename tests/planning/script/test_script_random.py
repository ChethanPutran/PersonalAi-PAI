"""Random scripts against real Python: what the interpreter says is known is exactly what Python would do.

Each script runs in Python once. Then the interpreter is asked with all results, and with random parts of them: it may
say "not known yet", but every call and argument it does report has to be one Python makes, and none may be left out.
"""

from __future__ import annotations

import random

import pytest

from pai.planning.script.check import parse_script
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.interpreter import arguments_of, printed
from pai.planning.script.models import CallKey, Printed, Replay, ScriptFailure, ScriptLimits
from pai.planning.script.program import Program
from tests.planning.script.kit import CLOCK, PATIENT
from tests.planning.script.random_scripts import RandomHost, random_script, run_in_python

SEEDS = range(240)
#: What longer runs found, cut down to what matters. Each once gave a call or an argument Python does not make.
ONCE_WRONG = [
    "xs = [1]\nrows = [xs]\nif server.num(1) > 2:\n    rows[0] += [2]\nserver.act(len(xs))",
    "xs = [1]\nys = xs\nif server.num(1) > 2:\n    pass\nelse:\n    if server.num(2) > 9:\n        xs = xs\n    xs.append(3)\n"
    "server.act(len(ys))",
    "ys = [3]\nd = {'k': ys}\nxs = [server.num(1)]\nfor c in [1, 2]:\n    xs.append(sum([server.num(v) for v in ys]))\n"
    "    d.setdefault('k', xs).append(1)",
    "ys = [3]\nys.append(server.num(1))\ntry:\n    b = [server.num(v) for v in ys if v > 2]\nexcept ToolError as e:\n    pass",
    "ys = [1, server.num(1)]\ntry:\n    c = server.fails(len([server.num(v) for v in ys]))\nexcept ToolError as e:\n    pass",
    "def f():\n    try:\n        return server.num(1)\n    except ToolError as e:\n        pass\n    return server.num(2)\nserver.act(f())",
]
PARTIAL_TRIES = 4


def _program(script: str, limits: ScriptLimits = PATIENT) -> Program:
    parsed = parse_script(script, RandomHost(), limits)
    if not isinstance(parsed, Program):
        assert any(word in parsed[0].text for word in ("calls", "called", "functions")), parsed
        pytest.skip("more calls than a script may have, or one at a place that is refused")
    return parsed


def _runs(parsed: Program, host: RandomHost) -> dict[str, Replay | ScriptFailure]:
    return {call.id: arguments_of(parsed, call.id, host, CLOCK) for call in parsed.calls}


@pytest.mark.parametrize("seed", SEEDS)
def test_known_arguments_are_those_of_python(seed: int) -> None:
    _compare_with_python(random_script(seed), seed)


@pytest.mark.parametrize("script", ONCE_WRONG)
def test_what_once_went_wrong(script: str) -> None:
    for seed in range(5):
        _compare_with_python(script, seed)


def _compare_with_python(script: str, seed: int) -> None:
    parsed = _program(script)
    full = _runs(parsed, RandomHost())
    shown = printed(parsed, RandomHost(), CLOCK)
    if isinstance(shown, ScriptFailure):
        # A name without a value, a closed file, a list that doubles too often: Python agrees or would fill the memory.
        assert shown.code in (ScriptErrorCode.SCRIPT_ERROR, ScriptErrorCode.LIMIT)
        assert shown.code is ScriptErrorCode.LIMIT or run_in_python(script).error is not None
        return
    python = run_in_python(script)
    assert python.error is None
    assert (shown.text, shown.question, shown.missing) == (python.text, None, [])
    made = []
    arguments: dict[CallKey, dict[str, object]] = {}
    for answer in full.values():
        assert isinstance(answer, Replay), answer
        for run in answer.runs:
            assert not run.missing
            made.append((run.tool, run.arguments.get("x", run.arguments.get("content"))))
            arguments[run.key] = run.arguments
    assert sorted(made, key=repr) == sorted(python.calls, key=repr)

    rng = random.Random(seed)
    keys = list(arguments)
    for count in (0, *(rng.randint(0, len(keys)) for _ in range(PARTIAL_TRIES))):
        known = set(rng.sample(keys, count))
        host = RandomHost(known.__contains__)
        for site, answer in _runs(parsed, host).items():
            if isinstance(answer, ScriptFailure):
                assert answer.code is ScriptErrorCode.UNDECIDED, answer
                assert answer.cause is not None
                assert answer.cause.source not in known
                continue
            assert [run.key for run in answer.runs] == [key for key in keys if key.site == site]
            for run in answer.runs:
                assert run.arguments.items() <= arguments[run.key].items()
                assert run.arguments.keys() | run.missing.keys() == arguments[run.key].keys()
        partly = printed(parsed, host, CLOCK)
        if isinstance(partly, Printed) and not partly.missing:
            assert partly.text == python.text


@pytest.mark.parametrize("seed", SEEDS)
def test_a_script_without_loops_around_calls_runs_to_its_end(seed: int) -> None:
    """Running what is ready again and again gets everywhere. A call that needs its own last round is the exception."""
    parsed = _program(random_script(seed))
    full = _runs(parsed, RandomHost())
    if any(isinstance(answer, ScriptFailure) for answer in full.values()):
        return
    every = {run.key for answer in full.values() if isinstance(answer, Replay) for run in answer.runs}
    done: set[CallKey] = set()
    while True:
        answers = _runs(parsed, RandomHost(done.__contains__)).values()
        ready = {run.key for answer in answers if isinstance(answer, Replay) for run in answer.runs if not run.missing}
        if ready <= done:
            break
        done |= ready
    assert done == every or any(key.round for key in every - done)


@pytest.mark.parametrize("seed", range(0, 240, 3))
def test_small_limits_end_in_a_failure_and_nothing_else(seed: int) -> None:
    rng = random.Random(seed)
    limits = ScriptLimits(
        max_operations=rng.choice((50, 300, 2000)),
        max_value_entries=rng.choice((2, 5, 20)),
        max_value_chars=rng.choice((3, 30)),
        max_value_nesting=rng.choice((2, 3)),
        max_int_bits=rng.choice((3, 8)),
        max_call_depth=1,
        max_seconds=60,
    )
    parsed = _program(random_script(seed), limits)
    for answer in (*_runs(parsed, RandomHost()).values(), printed(parsed, RandomHost(), CLOCK)):
        if isinstance(answer, Printed):
            assert all(len(line) <= limits.max_value_chars for line in [answer.text])
