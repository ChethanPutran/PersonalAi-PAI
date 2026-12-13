"""The reply prompt's tool-result block keeps every item of a result, however long its text fields are."""

import json

from pai.orchestration.result_block import fit_json


def papers(n, abstract=900):
    return [
        {
            "title": f"Paper {i} on vision-language-action models",
            "url": f"http://arxiv.org/abs/2608.{i:05d}v1",
            "authors": ["A One", "B Two", "C Three"],
            "published": "2026-08-17",
            "summary": "x" * abstract,
        }
        for i in range(n)
    ]


def result(n):
    return [
        {
            "task_id": "t1",
            "capability": "research.search_papers",
            "success": True,
            "output": {"source": "arxiv", "query": "VLA", "results": papers(n)},
        }
    ]


def test_five_long_papers_all_survive_even_when_their_abstracts_do_not_fit():
    block = fit_json(result(5), 1500)  # raw it is ~5 KB; the old cut at 800 kept one paper
    assert len(block) <= 1500
    data = json.loads(block)  # still valid JSON, not cut mid-token
    items = data[0]["output"]["results"]
    assert [i["title"] for i in items] == [f"Paper {i} on vision-language-action models" for i in range(5)]
    assert all(i["url"].startswith("http://arxiv.org/abs/") for i in items)


def test_generous_limit_keeps_text_untouched():
    block = fit_json(result(5), 20000)
    assert json.loads(block)[0]["output"]["results"][0]["summary"] == "x" * 900


def test_limit_is_respected_and_dropped_items_are_counted_when_nothing_else_fits():
    block = fit_json(result(40), 600)
    assert len(block) <= 600
    results = json.loads(block)[0]["output"]["results"]
    assert any(isinstance(r, str) and "more not shown" in r for r in results)
    assert results[0]["title"].startswith("Paper 0")


def test_small_values_and_edge_cases():
    assert fit_json([{"a": 1}], 100) == '[{"a":1}]'
    assert fit_json([], 0) == ""
    assert len(fit_json({"k": "y" * 5000}, 50)) <= 50  # a single huge record is still bounded
    assert fit_json({"d": object.__name__}, 100)  # non-JSON values are stringified, not raised
