"""The generic shrink engine and text helpers."""

from __future__ import annotations

from pai_prompts.shrink import (
    State,
    Step,
    cut_block,
    cuts_summary,
    estimate_tokens,
    first_sentence,
    keep_last_lines,
    shorten_lines,
    shrink,
)


def _render(state: State) -> str:
    return f"RULES\n{state['history']}\n{state['memory']}"


def _cut(part: str, chars: int) -> Step:
    def apply(st: State) -> State | None:
        new = cut_block(st[part], chars)
        return None if new == st[part] else {**st, part: new}

    return (f"{part}_{chars}", part, apply)


STATE: State = {"history": "h" * 400, "memory": "m" * 400}


def test_stops_once_enough_is_saved() -> None:
    result = shrink(STATE, [_cut("history", 100), _cut("memory", 100)], _render, need_tokens=50)
    assert result.reached
    assert [c.step for c in result.cuts] == ["history_100"]
    assert result.state["memory"] == STATE["memory"]
    assert result.tokens_before == estimate_tokens(_render(STATE))
    assert cuts_summary(result)["cuts"] == [f"history:history_100:-{result.tokens_before - result.tokens_after}"]


def test_skips_steps_that_do_not_help_and_reports_not_reached() -> None:
    useless: Step = ("same", "history", lambda st: dict(st))
    result = shrink(STATE, [useless, _cut("memory", 300)], _render, need_tokens=10_000)
    assert not result.reached
    assert [c.step for c in result.cuts] == ["memory_300"]


def test_custom_estimator() -> None:
    calls: list[str] = []

    def by_lines(text: str) -> int:
        calls.append(text)
        return text.count("\n") + 1

    result = shrink({"history": "a\nb\nc", "memory": ""}, [], _render, need_tokens=1, estimate=by_lines)
    assert calls and result.tokens_before == by_lines(_render({"history": "a\nb\nc", "memory": ""}))


def test_text_helpers() -> None:
    assert shorten_lines("short\n" + "x" * 20, 5) == "short\nxxxxx…"
    assert keep_last_lines("1\n2\n3", 2) == "[earlier messages omitted]\n2\n3"
    assert keep_last_lines("1\n2", 5) == "1\n2"
    assert cut_block("line one\nline two", 12, "[cut]") == "line one\n[cut]"
    assert first_sentence("First one. Second one.") == "First one."
    assert first_sentence("x" * 200, limit=10) == "x" * 10 + "…"
    assert estimate_tokens(None) == 0
    assert estimate_tokens("abcde") == 2
