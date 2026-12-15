"""text.format: the pure template filler (placeholders only, lists, refused objects, caps) and the capability standard."""

import asyncio

import jsonschema
import pytest

from pai.dataops.builtins import FORMAT_OUTPUT, build_dataops_capabilities
from pai.dataops.format import HARD_MAX_CHARS, MAX_VALUE_CHARS, format_text, format_values


def test_one_line_per_host_from_three_results():
    r = format_text("github.com: {gh}\npypi.org: {pypi}\nexample.org: {ex}", {"gh": True, "pypi": False, "ex": "ok"})
    assert r.text == "github.com: true\npypi.org: false\nexample.org: ok" and not r.truncated
    assert r.chars == len(r.text)


def test_numbers_and_lists():
    assert format_text("took {ms} ms", {"ms": 12.5}).text == "took 12.5 ms"
    places = [{"name": "Third Wave"}, {"name": "Blue Tokai"}]
    assert format_text("Shops:\n{shops}", {"shops": places}).text == "Shops:\nThird Wave\nBlue Tokai"
    # inside a sentence, a list becomes one line
    assert format_text("Shops: {shops}.", {"shops": places}).text == "Shops: Third Wave Blue Tokai."


def test_a_value_keeps_its_lines_only_when_it_is_alone_on_its_template_line():
    logs = "line 1\nline 2\n"
    assert format_text("Log:\n{log}\nend", {"log": logs}).text == "Log:\nline 1\nline 2\n\nend"
    assert format_text("Log: {log} end", {"log": logs}).text == "Log: line 1 line 2 end"
    assert format_text("{x}", {"x": "a\x00b\x1bc"}).text == "a b c"  # control characters never pass


def test_placeholders_are_names_only_and_a_value_is_never_expanded_again():
    r = format_text("{a} {a.__class__} {a[0]} {a:>9} {{a}}", {"a": "{b}"})
    assert r.text == "{b} {a.__class__} {a[0]} {a:>9} {{b}}"


@pytest.mark.parametrize(
    "template,values,message",
    [
        ("{a} {b}", {"a": 1}, "no value"),
        ("{a}", {"a": 1, "b": 2}, "never uses"),
        ("{a}", {"a": {"name": "x"}}, "ONE field"),
        ("{a}", {"a": None}, "empty"),
        ("", {}, "template"),
        ("x" * 2001, {}, "longer than"),
        (5, {}, "template"),
    ],
)
def test_refusals(template, values, message):
    with pytest.raises(ValueError, match=message):
        format_text(template, values)


def test_every_cut_is_reported():
    r = format_text("{a}|{b}", {"a": "x" * (MAX_VALUE_CHARS + 50), "b": "short"})
    assert r.truncated and r.truncated_values == ["a"] and len(r.text) == MAX_VALUE_CHARS + len("|short")
    r = format_text("{a}", {"a": "y" * 100}, max_chars=10)
    assert r.truncated and r.truncated_values == [] and len(r.text) == 10
    r = format_text("{a}{b}{c}{d}{e}{f}", {k: "z" * MAX_VALUE_CHARS for k in "abcdef"}, max_chars=10**9)
    assert len(r.text) == HARD_MAX_CHARS and r.truncated


def test_settings_are_not_values():
    assert format_values({"template": "t", "max_chars": 9, "gh": 1, "values": {}}) == {"gh": 1}


def _cap():
    return next(c for c in build_dataops_capabilities() if c.id == "text.format")


def test_the_handler_result_matches_its_declared_output():
    cap = _cap()
    for params in (
        {"template": "a: {a}", "a": "x"},
        {"template": "{l}", "l": ["p", "q"], "max_chars": 3},
    ):
        jsonschema.validate(params, cap.parameters)
        jsonschema.validate(asyncio.run(cap.handler(params)), FORMAT_OUTPUT)
    with pytest.raises(ValueError):
        asyncio.run(cap.handler({"template": "{missing}"}))


def test_standard_declaration():
    cap = _cap()
    assert cap.output is FORMAT_OUTPUT and not cap.requires_confirmation and cap.parameters["required"] == ["template"]
