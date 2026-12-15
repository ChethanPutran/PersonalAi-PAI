"""data.select: the pure selector (every operator, typed comparison, skipped reporting) and the capability standard."""

import asyncio

import jsonschema
import pytest

from pai.dataops.builtins import SELECT_OUTPUT, build_dataops_capabilities
from pai.dataops.select import MAX_CLAUSES, MAX_FIRST, SelectOp, select_items

FILES = [
    {"name": "app.log", "kind": "file", "size": 9_100_000, "modified": "2026-12-10T08:00:00Z"},
    {"name": "db.log", "kind": "file", "size": 7_400_000, "modified": "2026-12-14T09:30:00Z"},
    {"name": "old.log", "kind": "file", "size": 120, "modified": "2025-01-01T00:00:00Z"},
    {"name": "notes.txt", "kind": "file", "size": 300, "modified": "2026-12-15T10:00:00+05:30"},
    {"name": "archive", "kind": "dir", "size": 4096, "modified": "2026-11-01T00:00:00Z"},
]
CONTAINERS = [
    {"name": "web-front", "image": "nginx", "state": "running", "status": "Up 2 days"},
    {"name": "redis-cache", "image": "redis", "state": "running", "status": "Up 2 days"},
    {"name": "analytics-db", "image": "postgres", "state": "exited", "status": "Exited (1) 3 hours ago"},
]


def w(field, op, value):
    return {"field": field, "op": op, "value": value}


def names(result):
    return [i["name"] if isinstance(i, dict) else i for i in result.items]


def test_the_exited_container_is_picked_by_its_state():
    r = select_items(CONTAINERS, where=[w("state", "eq", "exited")])
    assert r.first["name"] == "analytics-db" and r.count == 1 and r.matched == 1 and r.skipped == 0


def test_the_newest_and_the_biggest_by_typed_sorting():
    newest = select_items(FILES, where=[w("kind", "eq", "file")], sort_by="modified", order="desc", first=1)
    # 2026-12-15T10:00+05:30 is 04:30 UTC, after db.log's 2026-12-14T09:30Z: times compare as times, not as text
    assert newest.first["name"] == "notes.txt" and newest.count == 1 and newest.matched == 4
    biggest = select_items(FILES, sort_by="size", order="desc", first=2)
    assert names(biggest) == ["app.log", "db.log"]
    assert names(select_items(FILES, sort_by="size", order="asc", first=1)) == ["old.log"]


@pytest.mark.parametrize(
    "clause,expected",
    [
        (w("size", "gt", 1_048_576), ["app.log", "db.log"]),
        (w("size", "ge", 7_400_000), ["app.log", "db.log"]),
        (w("size", "lt", 300), ["old.log"]),
        (w("size", "le", 300), ["old.log", "notes.txt"]),
        (w("size", "eq", "120"), ["old.log"]),  # a number written as text is still a number
        (w("kind", "ne", "file"), ["archive"]),
        (w("name", "contains", "LOG"), ["app.log", "db.log", "old.log"]),  # text ignores case
        (w("name", "startswith", "a"), ["app.log", "archive"]),
        (w("name", "endswith", ".txt"), ["notes.txt"]),
        (w("name", "matches_glob", "*.LOG"), ["app.log", "db.log", "old.log"]),
        (w("modified", "gt", "2026-12-01"), ["app.log", "db.log", "notes.txt"]),
        (w("modified", "lt", "2026-01-01T00:00:00Z"), ["old.log"]),
    ],
)
def test_every_operator(clause, expected):
    assert names(select_items(FILES, where=[clause])) == expected


def test_every_operator_is_covered_by_the_table_above():
    assert {o.value for o in SelectOp} == {
        "eq",
        "ne",
        "gt",
        "ge",
        "lt",
        "le",
        "contains",
        "startswith",
        "endswith",
        "matches_glob",
    }


def test_clauses_are_anded():
    r = select_items(FILES, where=[w("kind", "eq", "file"), w("size", "gt", 200), w("name", "endswith", ".log")])
    assert names(r) == ["app.log", "db.log"]


def test_a_value_that_cannot_be_compared_is_skipped_and_counted_never_guessed():
    items = [{"name": "a", "size": 10}, {"name": "b", "size": "big"}, {"name": "c"}, {"name": "d", "size": None}]
    r = select_items(items, where=[w("size", "gt", 5)])
    assert names(r) == ["a"] and r.skipped == 3
    r = select_items(items, sort_by="size", order="desc")
    assert names(r) == ["b", "a"] and r.skipped == 2  # "big" and 10 sort as text; missing/null are left out
    r = select_items([{"t": "yesterday"}, {"t": "2026-12-01"}], where=[w("t", "gt", "2026-01-01")])
    assert r.count == 1 and r.skipped == 1
    r = select_items([{"n": {"deep": 1}}, {"n": [1]}], where=[w("n", "eq", 1)])
    assert r.count == 0 and r.skipped == 2  # an object or a list is never compared


def test_plain_values_select_without_a_field():
    assert select_items([3, 11, 7], sort_by=None, order="desc", first=1).first == 11
    assert select_items(["b.log", "a.pdf", "c.pdf"], where=[{"op": "endswith", "value": ".pdf"}]).items == [
        "a.pdf",
        "c.pdf",
    ]


def test_an_empty_selection_is_a_normal_result():
    r = select_items(CONTAINERS, where=[w("state", "eq", "paused")])
    assert r.first is None and r.items == [] and r.count == 0
    assert select_items([]).first is None


def test_items_are_returned_unchanged_and_first_is_capped():
    big = [{"i": n} for n in range(200)]
    r = select_items(big)
    assert r.count == MAX_FIRST and r.matched == 200 and r.items[0] is big[0]


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"items": "not a list"}, "must be a list"),
        ({"items": FILES, "where": [w("size", "gt", 1)] * (MAX_CLAUSES + 1)}, "at most"),
        ({"items": FILES, "where": [w("size", "between", 1)]}, "not one of"),
        ({"items": FILES, "where": [w("size.bytes", "gt", 1)]}, "plain top-level field"),
        ({"items": FILES, "where": [w("name", "eq", {"$ref": {"task": "t"}})]}, "one literal"),
        ({"items": FILES, "where": [w("name", "contains", 5)]}, "must be text"),
        ({"items": FILES, "where": [{"field": "a", "op": "eq", "value": 1, "or": []}]}, "exactly"),
        ({"items": FILES, "where": {"field": "a"}}, "is a list"),
        ({"items": FILES, "sort_by": "a b"}, "plain top-level"),
        ({"items": FILES, "order": "biggest"}, "asc or desc"),
        ({"items": FILES, "first": 0}, "from 1 to"),
        ({"items": FILES, "first": MAX_FIRST + 1}, "from 1 to"),
        ({"items": FILES, "first": True}, "from 1 to"),
    ],
)
def test_a_malformed_request_is_refused_with_a_message(kwargs, message):
    items = kwargs.pop("items")
    with pytest.raises(ValueError, match=message):
        select_items(items, **kwargs)


def _cap():
    return next(c for c in build_dataops_capabilities() if c.id == "data.select")


def test_the_handler_result_matches_its_declared_output():
    cap = _cap()
    for params in (
        {"items": CONTAINERS, "where": [w("state", "eq", "exited")]},
        {"items": FILES, "sort_by": "size", "order": "desc", "first": 1},
        {"items": [1, 2, 3]},
        {"items": []},
    ):
        jsonschema.validate(params, cap.parameters)
        jsonschema.validate(asyncio.run(cap.handler(params)), SELECT_OUTPUT)
    with pytest.raises(ValueError):
        asyncio.run(cap.handler({"items": "x"}))


def test_standard_declaration():
    cap = _cap()
    assert cap.output is SELECT_OUTPUT and not cap.requires_confirmation and cap.parameters["required"] == ["items"]
