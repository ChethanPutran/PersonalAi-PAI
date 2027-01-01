"""Calls that reach outside: which places a script has, which rounds they run in, and what they are given."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from pai.config.models.security import ScriptConfig
from pai.planning.script.errors import ScriptErrorCode
from pai.planning.script.interpreter import arguments_of
from pai.planning.script.models import CallKey, Printed, Replay, ScriptClock, ScriptFailure, ScriptLimits
from tests.planning.script.kit import CLOCK, Host, calls, issues, output, program, runs, said

LISTING = [{"name": name, "path": f"/d/{name}", "size": size} for size, name in enumerate("abcd")]


def _sites(text: str) -> list[tuple[str, str, int]]:
    return [(call.id, call.tool, call.line) for call in program(text).calls]


def _rounds(text: str, site: str, host: Host | None = None) -> list[tuple[int, ...]]:
    answer = calls(text, site, host)
    assert isinstance(answer, Replay), answer
    return [run.key.round for run in answer.runs]


def test_places_are_numbered_in_the_order_python_gets_to_them() -> None:
    text = (
        "def later():\n    server.rm('p')\n"
        "a = server.ls(server.cat('q'))\n"
        "later()\n"
        "if a:\n    notify('t', server.cat('r'))\n"
        "later()"
    )
    assert _sites(text) == [
        ("c1", "server.cat", 3),
        ("c2", "server.ls", 3),
        ("c3", "server.rm", 2),
        ("c4", "server.cat", 6),
        ("c5", "notify", 6),
        ("c6", "server.rm", 2),
    ]


def test_a_function_that_is_never_called_has_no_places() -> None:
    assert _sites("def f():\n    server.rm('p')\nnotify('t', 'm')") == [("c1", "notify", 3)]


def test_arguments_get_their_names_and_become_plain_data() -> None:
    text = (
        "when = datetime(2026, 5, 1, 8, 0)\n"
        "server.ls('/d', {'a': (1, 2), 'when': when, 1: None}, sort={3}, limit=range(2), type=when.date())"
    )
    assert runs(text, "c1") == [
        {
            "path": "/d",
            "pattern": {"a": [1, 2], "when": "2026-05-01T08:00:00+05:30", "1": None},
            "sort": [3],
            "limit": [0, 1],
            "type": "2026-05-01",
        }
    ]


@pytest.mark.parametrize(
    "value", ["float('nan')", "float('inf')", "lambda: 1", "len", "{(1, 2): 3}", "timedelta(1)", "re.search('a', 'a')"]
)
def test_what_is_not_plain_data_cannot_be_given_to_a_tool(value: str) -> None:
    answer = calls(f"server.cat({value})", "c1")
    assert isinstance(answer, ScriptFailure)
    assert answer.code is ScriptErrorCode.SCRIPT_ERROR


def test_rounds_count_by_position_in_every_loop() -> None:
    nested = "for a in 'xyz':\n    for b in 'pq':\n        if b == 'q' and a != 'y':\n            server.cat(a)"
    assert _rounds(nested, "c1") == [(0, 1), (2, 1)]
    assert _rounds("[server.cat(a + b) for a in 'xy' if a != 'x' for b in 'pq']", "c1") == [(1, 0), (1, 1)]
    inside = "def f(names):\n    for name in names:\n        server.cat(name)\nfor names in ['ab', 'c']:\n    f(names)"
    assert _rounds(inside, "c1") == [(0, 0), (0, 1), (1, 0)]


def test_a_round_keeps_its_number_when_an_earlier_condition_is_known() -> None:
    text = "for f in server.ls('/d'):\n    if f.size != 1:\n        server.cat(f.path)"
    assert _rounds(text, "c2", Host({"server.ls": LISTING})) == [(0,), (2,), (3,)]


def test_every_call_of_a_function_has_its_own_places_and_scope() -> None:
    text = "def f(name):\n    text = server.cat(name)\n    return text\nnotify(f('a'), f('b'))"
    host = Host({"server.cat": lambda call: call.arguments["path"].upper()})
    assert runs(text, "c1", host) == [{"path": "a"}]
    assert runs(text, "c2", host) == [{"path": "b"}]
    assert runs(text, "c3", host) == [{"title": "A", "message": "B"}]


def test_the_result_of_a_round_is_found_by_its_key() -> None:
    host = Host({"server.cat": "x"})
    runs("for name in 'ab':\n    server.cat(name)\nnotify('t', 'm')", "c2", host)
    assert host.asked == [CallKey(site="c1", round=(0,)), CallKey(site="c1", round=(1,)), CallKey(site="c2")]


def test_a_replay_stops_when_nothing_that_follows_matters() -> None:
    text = "server.cat('a')\nnotify('t', 'm')\nserver.cat(1 / 0)\nserver.cat('c')"
    host = Host({"server.cat": "x"})
    assert runs(text, "c2", host) == [{"title": "t", "message": "m"}]
    assert [key.site for key in host.asked] == ["c1", "c2"]
    answer = calls(text, "c4", host)
    assert isinstance(answer, ScriptFailure)
    assert (answer.code, answer.line) == (ScriptErrorCode.SCRIPT_ERROR, 3)


def test_nothing_runs_while_replaying_twice_gives_the_same() -> None:
    text = "for f in server.ls('/d'):\n    notify(f.name, datetime.now().isoformat())"
    host = Host({"server.ls": LISTING})
    first = calls(text, "c2", host)
    time.sleep(0.01)
    assert calls(text, "c2", host) == first


def test_an_unknown_place_is_the_callers_mistake() -> None:
    with pytest.raises(ValueError, match="c9"):
        calls("notify('t', 'm')", "c9")


# ------------------------------------------------------------------ files


def test_a_file_is_written_once_at_the_end_of_its_block() -> None:
    text = (
        "with server.open('/a', 'w', encoding='utf-8') as file:\n"
        "    for name in 'xy':\n        file.write(f'{name}\\n')\n    notify('t', 'm')\n"
    )
    assert _sites(text) == [("c1", "notify", 4), ("c2", "server.open", 1)]
    assert runs(text, "c2") == [{"path": "/a", "mode": "w", "content": "x\ny\n"}]


def test_short_ways_to_read_and_write() -> None:
    text = "phone.open('/b', 'a').write(server.open('/a').read().upper())"
    host = Host({"server.open": "text"})
    assert runs(text, "c1", host) == [{"path": "/a", "mode": "r"}]
    assert runs(text, "c2", host) == [{"path": "/b", "mode": "a", "content": "TEXT"}]


def test_reading_goes_on_where_it_stopped_like_in_python() -> None:
    host = Host({"server.open": "a\nb\n"})
    assert said("with server.open('/a') as f:\n    print(f.readlines(), len(f.read()))", host) == (
        "['a\\n', 'b\\n'] 0\n"
    )
    assert (
        said("with server.open('/a') as f:\n    for line in f.readlines():\n        print(line.strip())", host)
        == "a\nb\n"
    )


def test_two_files_in_one_block() -> None:
    text = "with server.open('/a') as a, server.open('/b', 'w') as b:\n    b.write(a.read())"
    assert runs(text, "c2", Host({"server.open": "x"})) == [{"path": "/b", "mode": "w", "content": "x"}]


@pytest.mark.parametrize(
    "text",
    [
        "with server.open('/a', 'w') as f:\n    f.write('x')\nf.write('y')",
        "with server.open('/a', 'w') as f:\n    f.read()",
        "with server.open('/a') as f:\n    f.write('x')",
        "with server.open('/a', 'w') as f:\n    f.write(1)",
    ],
)
def test_a_file_used_the_wrong_way_is_a_mistake(text: str) -> None:
    answer = output(f"{text}\nprint('done')", Host({"server.open": "x"}))
    assert isinstance(answer, ScriptFailure)
    assert answer.code is ScriptErrorCode.SCRIPT_ERROR


@pytest.mark.parametrize(
    "text",
    [
        "server.open('/a', 'rb').read()",
        "server.open('/a', 'r+').read()",
        "mode = 'w'\nserver.open('/a', mode).write('x')",
        "f = server.open('/a')",
        "server.open('/a')",
        "server.open()",
        "for line in server.open('/a'):\n    pass",
    ],
)
def test_other_ways_to_open_are_refused(text: str) -> None:
    assert issues(text)


def test_a_file_is_written_when_the_block_is_left_on_purpose() -> None:
    text = "for name in 'ab':\n    with server.open(name, 'w') as f:\n        f.write(name)\n        if name == 'a':\n            continue\n        break"
    assert [run["path"] for run in runs(text, "c1")] == ["a", "b"]


# ------------------------------------------------------------------ print, ask, schedules


def test_ask_ends_the_script() -> None:
    answer = output("print('a')\nask(f'Which {1 + 1}?')\nprint('b')")
    assert answer == Printed(text="a\n", question="Which 2?", missing=[])
    assert runs("ask('?')\nnotify('t', 'm')", "c1") == []
    inside = "def f(x):\n    if x:\n        ask('?')\n    return 1\nf(0)\nf(1)\nnotify('t', 'm')"
    assert runs(inside, "c1") == []


def test_a_schedule_is_one_call_and_its_function_does_not_run_now() -> None:
    text = "name = 'x'\n@every('day 09:00', tz='Asia/Tokyo')\ndef job():\n    notify(name, 1 / 0)\nprint('set')"
    assert _sites(text) == [("c1", "every", 2)]
    assert runs(text, "c1") == [{"when": "day 09:00", "tz": "Asia/Tokyo"}]
    assert said(text, Host({"every": {"id": "s1"}})) == "set\n"
    assert issues("@at('15:00')\ndef job():\n    notify('t', 'm')\njob()")


def test_constants_of_the_host_are_values() -> None:
    assert runs("server.ls(laptop.downloads, type=laptop)", "c1") == [{"path": "/home/u/Downloads", "type": "laptop"}]


def test_tools_can_be_imported_under_another_name() -> None:
    text = "from server import ls as listing\nfrom device import phone\nlisting('/d')\nphone.notify('t', 'm')"
    assert [tool for _site, tool, _line in _sites(text)] == ["server.ls", "phone.notify"]


# ------------------------------------------------------------------ the clock and the settings


def test_the_time_is_the_start_of_the_plan_in_the_users_zone() -> None:
    clock = ScriptClock(start=datetime(2026, 12, 31, 20, 0, tzinfo=UTC), timezone="Asia/Kolkata")
    text = "notify(datetime.now().isoformat(), date.today().isoformat())"
    answer = arguments_of(program(text), "c1", Host(), clock)
    assert isinstance(answer, Replay)
    assert answer.runs[0].arguments == {"title": "2027-01-01T01:30:00+05:30", "message": "2027-01-01"}


def test_dates_of_a_result_and_of_the_script_can_be_compared() -> None:
    host = Host(
        {"server.ls": [{"modified": datetime(2026, 12, 30, 12, 0, tzinfo=UTC)}, {"modified": datetime(2020, 1, 1)}]}
    )
    text = "day_ago = datetime.now() - timedelta(days=1)\nprint([f.modified > day_ago for f in server.ls('/d')])"
    assert said(text, host) == "[True, False]\n"
    assert CLOCK.now().tzinfo is not None


def test_the_settings_have_the_defaults_of_the_limits() -> None:
    config, limits = ScriptConfig(), ScriptLimits()
    assert config.model_dump() == {name: getattr(limits, name) for name in ScriptConfig.model_fields}
    for name in ScriptConfig.model_fields:
        with pytest.raises(ValidationError):
            ScriptConfig.model_validate({name: 0})
