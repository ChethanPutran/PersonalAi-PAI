"""Results that are not there: every row of section 6 of PAI-ORCH-043, for both reasons."""

from __future__ import annotations

import pytest

from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.models import MissingReason, Printed, Replay, ScriptFailure
from tests.planning.script.kit import Host, calls, output, runs, said

BOTH = pytest.mark.parametrize("reason", list(MissingReason))
LISTING = [{"name": name, "path": f"/d/{name}", "size": size} for size, name in enumerate("abc")]


def _host(reason: MissingReason, **answers: object) -> Host:
    """``server.cat`` (and only that) has no result, for this reason."""
    failed = {"server.cat": "no such file"} if reason is MissingReason.FAILED else {}
    return Host({"server.ls": LISTING, "server.grep_count": 3, **answers}, failed=failed)


def _missing(text: str, host: Host) -> list[MissingReason]:
    result = output(text, host)
    assert isinstance(result, Printed), result
    assert not result.text
    return [missing.reason for missing in result.missing]


@BOTH
@pytest.mark.parametrize(
    "expression",
    [
        "x + 'a'",
        "'a' + x",
        "x == 'a'",
        "x in ['a']",
        "x is None",
        "not x",
        "f'{x}'",
        "f'{x!r}'",
        "x.strip()",
        "x.name",
        "x['name']",
        "x[1:]",
        "len(x)",
        "str([x])",
        "sorted([x, 'a'])",
        "[1] == [x]",
        "{x: 1}",
        "{x}",
        "{'a': 1}[x]",
        "', '.join([x])",
        "json.dumps({'a': x})",
        "'a' if x else 'b'",
        "x and 'a'",
        "x or 'a'",
        "1 < 2 < len(x)",
        "[v for v in x]",
        "[v for v in [1, 2] if x]",
        "(lambda v: v)(x)",
        "-len(x)",
        "x(1)",
        "max([1, len(x)])",
        "sorted([1, 2], key=lambda v: x)",
        "[1, 2][len(x):]",
        "datetime.fromisoformat(x)",
        "re.search(x, 'a')",
        "isinstance(x, str)",
    ],
)
def test_what_is_made_from_a_missing_value_is_missing(expression: str, reason: MissingReason) -> None:
    assert _missing(f"x = server.cat('p')\nprint({expression})", _host(reason)) == [reason]


@BOTH
@pytest.mark.parametrize(
    "text",
    [
        "print(len([x, 1]), [x, 1][1])",
        "print(len({'a': x, 'b': 1}), {'a': x, 'b': 1}['b'])",
        "a = []\na.append(x)\na.append(1)\nprint(len(a), a[1])",
        "a = [1]\na.insert(0, x)\nprint(len(a), a[1])",
        "a = {}\na['n'] = x\na['m'] = 1\nprint(len(a), a['m'])",
        "a = {'b': 1}\na.setdefault('a', x)\nprint(len(a), a['b'])",
        "a, b = x, 1\nprint(2, b)",
        "a = [server.cat(f) for f in ['p', 'q']]\nprint(len(a), 1)",
        "print(2, {'a': 1}.get('a', x))",
        "print(2, False and x or 1)",
        "print(2, next(v for v in [1, x]))",
        "a = [x, 1]\na += [2]\na.pop()\nprint(len(a), a[1])",
        "def f(v):\n    return 1\nprint(2, f(x))",
        "a = 0\nfor v in [x, 1]:\n    a = v\nprint(2, a)",
    ],
)
def test_a_list_or_dict_with_a_gap_is_still_known(text: str, reason: MissingReason) -> None:
    assert said(f"x = server.cat('p')\n{text}", _host(reason)) == "2 1\n"


@BOTH
@pytest.mark.parametrize(
    "block",
    [
        "a = 2",
        "a += 1",
        "for a in [1]:\n        pass",
        "a, b = 1, 2",
        "def a():\n        pass",
    ],
)
def test_a_name_an_open_block_could_set_is_missing(block: str, reason: MissingReason) -> None:
    assert _missing(f"a = 1\nif server.cat('p'):\n    {block}\nprint(a)", _host(reason)) == [reason]


CHANGES = [
    "a.append(1)",
    "b.append(1)",
    "b += [1]",
    "b[0] = 1",
    "rows[0].append(1)",
    "rows[0] += [1]",
    "d['k'].append(1)",
    "d.get('k').append(1)",
    "for row in rows:\n        row.append(1)",
    "c = b\n    c.append(1)",
    "c, e = b, 1\n    c.append(1)",
    "add(b)",
    "add_to_a()",
    "pick(b).append(1)",
    "[row.append(1) for row in rows]",
    "sorted([1], key=lambda v: a.append(v) or v)",
    "sorted(rows, key=lambda row: row.append(1) or 1)",
    "list(map(add, rows))",
    "functions[0](b)",
    "call(add, b)",
    "first()\n    second()",
    "(b if 1 else 2).append(1)",
]


@BOTH
@pytest.mark.parametrize("block", CHANGES)
def test_a_list_an_open_block_could_change_is_missing_under_every_name(block: str, reason: MissingReason) -> None:
    text = (
        "a = [0]\nb = a\nrows = [a]\nd = {'k': a}\nother = [5]\n"
        "def add(items):\n    items.append(1)\ndef add_to_a():\n    a.append(1)\ndef pick(items):\n    return items\n"
        "def call(function, items):\n    function(items)\nfunctions = [add]\n"
        "def make(items):\n    def add_here():\n        items.append(1)\n    return add_here\n"
        "first = make([])\nsecond = make(a)\n"
        f"if server.cat('p'):\n    {block}\n"
    )
    assert _missing(f"{text}print(a)", _host(reason)) == [reason]
    if not any(word in block for word in ("call(", "functions", "lambda", "pick(")):  # those could do anything
        assert said(f"{text}print(other)", _host(reason)) == "[5]\n"


@BOTH
@pytest.mark.parametrize(
    "change",
    [
        "(a if x else b).append(1)",
        "(a if x else b)[0] = 1",
        "c = a if x else b\nc.append(1)",
        "c = a if x else b\nc += [1]",
        "c = a\nif x:\n    c = b\nc.append(1)",
        "c = a\nif x:\n    c = b\ne = c\ne.append(1)",
        "[a, b][len(x)].append(1)",
        "(x or a).append(1)",
        "d = {'k': a}\nd.get(x, b).append(1)",
        "c = []\nif x:\n    c.append(a)\nfor row in [1]:\n    c[0].append(1)",
        "c = []\nc.append(x)\nc.extend([a])\nc[len(x)].append(1)",
        "f = lambda: a\nif x:\n    f = lambda: 1\nf().append(1)",
        "def f():\n    a.append(1)\ng = f if x else 1\ng()",
        "def f():\n    if x:\n        return a\n    return b\nf().append(1)",
        "def f(items=a):\n    return items\n(f if x else f)().append(1)",
        "sorted(x, key=lambda v: a.append(v) or 1)",
        "max([a, b], key=lambda v: x).append(1)",
        "list(map(lambda v: a.append(v), x))",
        "[v for v in [a, b] if x][0].append(1)",
        "(a + x if 0 else [a] + x)[0].append(1)",
        "d = {x: a}\nd['k'].append(1)",
        "d = {}\nd[x] = a\nd['k'].append(1)",
        "for c in x:\n    a.append(c)",
    ],
)
def test_a_change_through_a_missing_value_reaches_what_it_may_be(change: str, reason: MissingReason) -> None:
    text = f"x = server.cat('p')\na = [0]\nb = [0]\n{change}\nprint(a)"
    assert _missing(text, _host(reason)) == [reason]


@BOTH
def test_a_change_of_a_missing_result_leaves_other_lists_alone(reason: MissingReason) -> None:
    text = "x = server.cat('p')\na = [3, 1]\nx.sort()\nx.append(a)\ncount = 0\ncount += len(x)\na.sort()\nprint(a)"
    assert said(text, _host(reason)) == "[1, 3]\n"


@BOTH
@pytest.mark.parametrize(
    "text",
    [
        "if x:\n    phone.notify('t', 'm')",
        "if x:\n    pass\nelse:\n    phone.notify('t', 'm')",
        "if not x:\n    ask('?')\nphone.notify('t', 'm')",
        "for v in x:\n    phone.notify('t', v)",
        "def f():\n    if x:\n        return\n    phone.notify('t', 'm')\nf()",
        "for v in [1, 2]:\n    if x:\n        break\n    phone.notify('t', 'm')",
        "for v in [1, 2]:\n    if x:\n        continue\n    phone.notify('t', 'm')",
        "for v in [1, 2]:\n    phone.notify('t', 'm')\n    if x:\n        break",
        "for v in [1]:\n    if x:\n        break\nelse:\n    phone.notify('t', 'm')",
        "x and phone.notify('t', 'm')",
        "phone.notify('t', 'm') if x else 1",
        "1 < len(x) < phone.notify('t', 'm')",
        "[phone.notify('t', v) for v in x]",
        "[phone.notify('t', v) for v in [1, 2] if x]",
        "def f():\n    phone.notify('t', 'm')\nif x:\n    f()",
        "with server.open('p', 'w') as file:\n    for v in x:\n        phone.notify('t', 'm')",
    ],
)
def test_a_call_that_hangs_on_a_missing_value_cannot_be_decided(text: str, reason: MissingReason) -> None:
    host = _host(reason)
    answer = calls(f"x = server.cat('p')\n{text}", "c2", host)
    assert isinstance(answer, ScriptFailure), answer
    assert answer.code is ScriptErrorCode.UNDECIDED
    assert answer.cause is not None
    assert (answer.cause.reason, answer.cause.source.site) == (reason, "c1")


@BOTH
@pytest.mark.parametrize(
    ("text", "site", "count"),
    [
        ("phone.notify('t', 'm')\nif server.cat('p'):\n    ask('?')", "c1", 1),
        ("if server.cat('p'):\n    a = 1\nphone.notify('t', 'm')", "c2", 1),
        ("def f():\n    if server.cat('p'):\n        return 1\n    return 2\nf()\nphone.notify('t', 'm')", "c2", 1),
        ("for v in [1, 2]:\n    if server.cat('p'):\n        continue\n    a = 1\nphone.notify('t', 'm')", "c2", 1),
        ("for v in [1, 2]:\n    phone.notify('t', 'm')\n    if server.cat('p'):\n        continue", "c1", 2),
        ("for v in [1, 2]:\n    if server.cat('p'):\n        break\nphone.notify('t', 'm')", "c2", 1),
        ("if 1 or server.cat('p'):\n    phone.notify('t', 'm')", "c2", 1),
        ("if 0 and server.cat('p'):\n    phone.notify('t', 'm')", "c2", 0),
        ("with server.open('p', 'w') as file:\n    file.write(server.cat('p'))\nphone.notify('t', 'm')", "c3", 1),
    ],
)
def test_a_call_that_does_not_hang_on_it_goes_ahead(text: str, site: str, count: int, reason: MissingReason) -> None:
    """More than section 6 says at first sight: ``return`` and ``continue`` only matter to what they could skip."""
    answer = calls(text, site, _host(reason))
    assert isinstance(answer, Replay), answer
    assert [run.missing for run in answer.runs] == [{}] * count


@BOTH
def test_missing_arguments_are_named_and_the_others_given(reason: MissingReason) -> None:
    answer = calls("x = server.cat('p')\nphone.notify('t', message=[x])", "c2", _host(reason))
    assert isinstance(answer, Replay)
    (run,) = answer.runs
    assert run.arguments == {"title": "t"}
    assert [(name, missing.reason) for name, missing in run.missing.items()] == [("message", reason)]


@BOTH
def test_a_missing_print_is_left_out_and_the_others_stay(reason: MissingReason) -> None:
    result = output("print('a')\nprint(server.cat('p'))\nprint('b')", _host(reason))
    assert isinstance(result, Printed)
    assert result.text == "a\nb\n"
    assert [missing.reason for missing in result.missing] == [reason]


@BOTH
def test_a_print_that_hangs_on_it_cannot_be_decided(reason: MissingReason) -> None:
    result = output("if server.cat('p'):\n    print('a')", _host(reason))
    assert isinstance(result, ScriptFailure)
    assert result.code is ScriptErrorCode.UNDECIDED


TRY = "try:\n    a = server.cat('p')\n    b = 'body'\nexcept ToolError as e:\n    b = f'handler: {e}'\n"


def test_a_failed_result_in_try_runs_the_handler() -> None:
    assert said(f"{TRY}print(b)", _host(MissingReason.FAILED)) == "handler: no such file\n"


def test_a_pending_result_in_try_leaves_open_what_either_part_sets() -> None:
    assert _missing(f"{TRY}print(b)", _host(MissingReason.PENDING)) == [MissingReason.PENDING]


def test_writing_a_text_changes_no_value_of_the_script() -> None:
    script = "rows = [1]\nif server.cat('p'):\n    server.open('q', 'w').write(str(rows))\nprint(rows)"
    assert said(script, _host(MissingReason.PENDING)) == "[1]\n"


def test_a_known_result_in_try_goes_on() -> None:
    assert said(f"{TRY}print(b)", Host({"server.cat": "x"})) == "body\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "try:\n    server.cat('p')\nexcept ToolError:\n    print('h')\nelse:\n    print('e')\nfinally:\n    print('f')",
            "h\nf\n",
        ),
        ("def f():\n    return server.cat('p')\ntry:\n    f()\nexcept ToolError:\n    print('h')", "h\n"),
        (
            "for v in [1, 2]:\n    try:\n        server.cat('p')\n    except ToolError:\n        print(v)\n        continue\n    print('no')",
            "1\n2\n",
        ),
        ("x = server.cat('p')\ntry:\n    y = x\nexcept ToolError:\n    print('h')", "h\n"),
        ("try:\n    with server.open('p') as file:\n        pass\nexcept ToolError as e:\n    print('h')", "h\n"),
        (
            "try:\n    with server.open('q', 'w') as file:\n        file.write(server.cat('p'))\nexcept ToolError as e:\n    print('h')",
            "h\n",
        ),
    ],
)
def test_ways_through_a_handler(text: str, expected: str) -> None:
    host = Host(failed={"server.cat": "x", "server.open": "y"})
    assert said(text, host) == expected


def test_a_file_is_not_written_when_its_block_fails() -> None:
    text = "try:\n    with server.open('q', 'w') as file:\n        file.write('half')\n        file.write(server.cat('p'))\nexcept ToolError:\n    pass"
    assert runs(text, "c2", Host(failed={"server.cat": "x"})) == []


def test_a_failed_reason_wins_over_a_pending_one() -> None:
    result = output("print(server.ls('p') + server.cat('p'))", Host(failed={"server.cat": "x"}))
    assert isinstance(result, Printed)
    assert [missing.reason for missing in result.missing] == [MissingReason.FAILED]


def test_one_failed_round_leaves_the_others_known() -> None:
    def cat(call: object) -> str:
        return "text"

    host = Host({"server.cat": cat}, known=lambda key: key.round != (1,))
    text = "texts = []\nfor name in 'abc':\n    texts.append(server.cat(name))\nfor text in texts:\n    phone.notify('t', text)"
    answer = calls(text, "c2", host)
    assert isinstance(answer, Replay)
    assert [bool(run.missing) for run in answer.runs] == [False, True, False]
