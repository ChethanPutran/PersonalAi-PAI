"""Deterministic postconditions on a task's result."""

import pytest

from pai.tasks.verification import verify_output


def v(pcs, output):
    return verify_output(pcs, output)


@pytest.mark.parametrize(
    "pc,output,ok",
    [
        ({"type": "not_empty"}, {"a": 1}, True),
        ({"type": "not_empty"}, {}, False),
        ({"type": "not_empty"}, "  ", False),
        ({"type": "not_empty"}, None, False),
        ({"type": "not_empty", "path": "/entries"}, {"entries": ["x"]}, True),
        ({"type": "not_empty", "path": "/entries"}, {"entries": []}, False),
        ({"type": "not_empty", "path": "/entries"}, {"other": 1}, False),  # missing counts as empty
        ({"type": "has_field", "path": "/id"}, {"id": None}, True),  # present, even if null
        ({"type": "has_field", "path": "/id"}, {"x": 1}, False),
        ({"type": "has_field", "path": "/a/b"}, {"a": {"b": 0}}, True),
        ({"type": "has_field", "path": "/items/1"}, {"items": ["a", "b"]}, True),
        ({"type": "has_field", "path": "/items/2"}, {"items": ["a", "b"]}, False),
        ({"type": "has_field", "path": "/a~1b"}, {"a/b": 1}, True),  # ~1 is '/'
        ({"type": "has_field", "path": "nope"}, {"nope": 1}, False),  # not a pointer
        ({"type": "min_items", "path": "/entries", "n": 2}, {"entries": [1, 2]}, True),
        ({"type": "min_items", "path": "/entries", "n": 2}, {"entries": [1]}, False),
        ({"type": "min_items", "path": "/entries", "n": 1}, {"entries": "abc"}, False),  # a string is not a list
        ({"type": "one_of", "path": "/status", "values": ["done", "ok"]}, {"status": "ok"}, True),
        ({"type": "one_of", "path": "/status", "values": ["done", "ok"]}, {"status": "failed"}, False),
        ({"type": "contains", "path": "/text", "text": "Introduction"}, {"text": "1. Introduction ..."}, True),
        ({"type": "contains", "path": "/text", "text": "Introduction"}, {"text": "Abstract"}, False),
        ({"type": "contains", "path": "/n", "text": "1"}, {"n": 1}, False),  # only text is searched
    ],
)
def test_each_check(pc, output, ok):
    assert v([pc], output).ok is ok


def test_all_failures_are_reported_and_the_manifest_message_wins():
    r = v(
        [
            {"type": "not_empty", "path": "/entries", "message": "The folder listing came back empty"},
            {"type": "has_field", "path": "/id"},
        ],
        {"entries": []},
    )
    assert not r.ok and r.failures[0] == "The folder listing came back empty" and "missing" in r.failures[1]
    assert "empty" in r.summary() and "missing" in r.summary()


def test_no_postconditions_always_pass_and_an_unknown_check_fails_closed():
    assert v(None, {"a": 1}).ok and v([], None).ok
    r = v([{"type": "regex", "path": "/a"}], {"a": 1})
    assert not r.ok and "unknown check" in r.failures[0]


def test_a_malformed_check_fails_that_check_instead_of_crashing():
    r = v([{"type": "min_items", "path": "/a", "n": "many"}], {"a": [1]})
    assert not r.ok and "could not run" in r.failures[0]


def test_a_long_manifest_message_is_cut():
    assert len(v([{"type": "not_empty", "message": "x" * 5000}], None).failures[0]) == 300
