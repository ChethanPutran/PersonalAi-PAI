"""What a call depends on: a table of cases, and random scripts where one result is changed at a time."""

from __future__ import annotations

from typing import Any

import pytest

from pai.planning.script.check import parse_script
from pai.planning.script.interpreter import arguments_of
from pai.planning.script.models import CallKey, Missing, Replay, ToolCall
from pai.planning.script.program import Program
from pai.planning.script.sites import Around, SiteUse, site_uses
from tests.planning.script.kit import CLOCK, PATIENT, Host
from tests.planning.script.random_scripts import RandomHost, random_script
from tests.planning.script.test_script_random import ONCE_WRONG


class OtherAnswer(RandomHost):
    """Gives another result than usual for the calls of one place."""

    def __init__(self, site: str) -> None:
        super().__init__()
        self._site = site

    def result(self, key: CallKey, call: ToolCall) -> Any:
        """The usual result, or another one of the same kind."""
        usual = super().result(key, call)
        if key.site != self._site or isinstance(usual, Missing):
            return usual
        if isinstance(usual, list):
            return [*usual[1:], 5, 6]
        return usual + 3 if isinstance(usual, int) else f"{usual}9"


def _made(program: Program, host: Host) -> dict[str, list[dict[str, Any]]] | None:
    """The arguments of all calls by place, ``None`` when the script has a mistake with these results."""
    answers = {call.id: arguments_of(program, call.id, host, CLOCK) for call in program.calls}
    if not all(isinstance(answer, Replay) for answer in answers.values()):
        return None
    return {
        site: [{**run.arguments, **dict.fromkeys(run.missing, "missing")} for run in answer.runs]
        for site, answer in answers.items()
        if isinstance(answer, Replay)
    }


def _through(uses: dict[str, SiteUse], first: frozenset[str]) -> set[str]:
    """The places behind ``first``: a result also depends on what its own call was given."""
    found: set[str] = set()
    todo = list(first)
    while todo:
        site = todo.pop()
        if site not in found:
            found.add(site)
            todo.extend(uses[site].decided_by.union(*uses[site].reads.values()))
    return found


def _compare(script: str) -> int:
    """Change every result in turn. Returns how many calls it mattered to."""
    parsed = parse_script(script, RandomHost(), PATIENT)
    if not isinstance(parsed, Program):
        return 0
    uses = {use.site.id: use for use in site_uses(parsed, RandomHost())}
    usual = _made(parsed, RandomHost())
    mattered = 0
    for changed in uses if usual else ():
        other = _made(parsed, OtherAnswer(changed))
        if usual is None or other is None:
            continue
        for site, use in uses.items():
            if usual[site] == other[site]:
                continue
            mattered += 1
            decided = _through(uses, use.decided_by)
            if len(usual[site]) != len(other[site]):
                assert changed in decided, f"{changed} decides how often {site} runs\n{script}"
                continue
            for name in {name for one in usual[site] for name in one}:
                if [one.get(name) for one in usual[site]] != [one.get(name) for one in other[site]]:
                    known = decided | _through(uses, use.reads.get(name, frozenset()))
                    assert changed in known, f"{changed} changes {name} of {site}\n{script}"
    return mattered


@pytest.mark.parametrize("first", range(0, 1200, 100))
def test_nothing_that_matters_is_left_out(first: int) -> None:
    assert sum(_compare(random_script(seed)) for seed in range(first, first + 100)) > 50


@pytest.mark.parametrize("script", ONCE_WRONG)
def test_the_hard_cases_of_the_interpreter(script: str) -> None:
    _compare(script)


def _uses(script: str) -> dict[str, SiteUse]:
    parsed = parse_script(script, Host(), PATIENT)
    assert isinstance(parsed, Program), parsed
    return {use.site.id: use for use in site_uses(parsed, Host())}


@pytest.mark.parametrize(
    ("script", "site", "reads", "decided"),
    [
        ("a = server.cat('/a')\nserver.cat(a)", "c2", {"path": {"c1"}}, set()),
        ("a = server.cat('/a')\nb = server.cat('/b')\nphone.notify('t', b)", "c3", {"title": set(), "message": {"c2"}}, set()),
        # what c2 was given is not read by c3: it only sees the result
        ("a = server.cat('/a')\nb = server.cat(a)\nserver.cat(b)", "c3", {"path": {"c2"}}, set()),
        ("a = server.cat('/a')\nx = []\ny = x\ny.append(a)\nserver.cat(x[0])", "c2", {"path": {"c1"}}, set()),
        ("def f(p):\n    return p + '/x'\na = server.cat('/a')\nserver.cat(f(a))", "c2", {"path": {"c1"}}, set()),
        ("a = server.cat('/a')\nif a:\n    b = '/x'\nelse:\n    b = '/y'\nserver.cat(b)", "c2", {"path": {"c1"}}, set()),
        ("a = server.ls('/a')\nif not a:\n    ask('which?')\nserver.cat('/x')", "c2", {"path": set()}, {"c1"}),
        ("a = server.ls('/a')\nif a:\n    server.cat('/x')", "c2", {"path": set()}, {"c1"}),
        ("a = server.ls('/a')\nx = ['/x']\nif a:\n    x.append('/y')\nserver.cat(x[-1])", "c2", {"path": {"c1"}}, set()),
        ("a = server.ls('/a')\nb = ''\nfor p in ['/x', '/y']:\n    if p in a:\n        break\n    b = p\nserver.cat(b)", "c2", {"path": {"c1"}}, set()),
        ("def f(p):\n    if p:\n        return '/x'\n    return '/y'\na = server.ls('/a')\nserver.cat(f(a))", "c2", {"path": {"c1"}}, set()),
        ("def f(p):\n    if not p:\n        ask('which?')\na = server.ls('/a')\nf(a)\nserver.cat('/x')", "c2", {"path": set()}, {"c1"}),
        ("a = server.cat('/a')\nwith server.open('/b', 'w') as f:\n    f.write(a)", "c2", {"path": set(), "mode": set(), "content": {"c1"}}, set()),
        ("a = server.cat('/a')\nserver.open('/b', 'w').write(a)", "c2", {"path": set(), "mode": set(), "content": {"c1"}}, set()),
        ("a = server.ls('/a')\nb = sorted(a, key=lambda f: f.size)\nserver.cat(b[0].path)", "c2", {"path": {"c1"}}, set()),
        # found is sorted after the loop: no round of c2 needs a result of c2
        ("b = []\nfor f in server.ls('/a'):\n    b.append((f.name, server.cat(f.path)))\nb.sort(key=lambda x: x[1])", "c2", {"path": {"c1"}}, {"c1"}),
        ("b = []\nfor f in server.ls('/a'):\n    b.append((f.name, server.cat(f.path)))\nc = max(b, key=lambda x: x[1])", "c2", {"path": {"c1"}}, {"c1"}),
        ("a = server.cat('/a')\nb = ['/x', '/y']\nb.sort(key=lambda x: x in a)\nserver.cat(b[0])", "c2", {"path": {"c1"}}, set()),
    ],
)  # fmt: skip
def test_what_a_call_depends_on(script: str, site: str, reads: dict[str, set[str]], decided: set[str]) -> None:
    use = _uses(script)[site]
    assert {name: set(found) for name, found in use.reads.items()} == reads
    assert set(use.decided_by) == decided


@pytest.mark.parametrize(
    ("script", "around"),
    [
        ("server.cat('/a')", set()),
        ("if len('a') > 1:\n    server.cat('/a')", {Around.CONDITION}),
        ("for p in ['/a']:\n    server.cat(p)", {Around.LOOP}),
        ("x = [server.cat(p) for p in ['/a']]", {Around.LOOP}),
        ("def f():\n    return server.cat('/a')\nx = f()", set()),
        ("def f():\n    return server.cat('/a')\nx = f() if len('a') > 1 else ''", {Around.CONDITION}),
        ("x = len('a') > 1 and server.cat('/a')", {Around.CONDITION}),
        ("try:\n    server.cat('/a')\nexcept ToolError:\n    pass", set()),
        ("b = len('a')\nif b:\n    ask('which?')\nserver.cat('/a')", {Around.EXIT}),
    ],
)
def test_what_is_around_a_call(script: str, around: set[Around]) -> None:
    assert set(_uses(script)["c1"].around) == around


@pytest.mark.parametrize(
    ("script", "handled"),
    [
        ("try:\n    server.cat('/a')\nexcept ToolError:\n    server.cat('/b')\nserver.cat('/c')", {"c1"}),
        ("try:\n    a = 1\nexcept ToolError:\n    pass\nelse:\n    server.cat('/a')", set()),
        ("try:\n    server.cat('/a')\nfinally:\n    server.cat('/b')", set()),
        (
            "def f():\n    return server.cat('/a')\ntry:\n    x = f()\nexcept ToolError:\n    x = ''\ny = f()",
            {"c1"},  # the same function, used again outside
        ),
    ],
)
def test_whose_failure_the_script_handles(script: str, handled: set[str]) -> None:
    assert {name for name, use in _uses(script).items() if use.in_try} == handled
