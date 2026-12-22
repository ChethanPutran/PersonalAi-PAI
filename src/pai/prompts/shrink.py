"""Prompt shrinking: what to give up, and in what order, when a prompt does not fit (design PAI-MEM-007).

`LLMRouter` raises `PromptTooLarge(over_by)` before a call that cannot fit the model's window (PAI-LLM-009). The caller then
runs `shrink` ONCE: a fixed, code-defined list of steps, each of which removes the least valuable and most reconstructible
text first, stopping as soon as enough tokens are saved. No model call, no I/O: the same input gives the same cuts.

How a step works: the caller keeps the prompt's parts in a small dict (`state`) and a `render(state) -> prompt` function
that rebuilds the prompt from them, including the PromptGuard inspection, so everything that reaches the model has been
guarded AFTER it was cut. A step takes the state and returns a shortened copy, or None when it has nothing left to cut. A
step that does not shrink the rendered prompt is skipped. Cuts remove whole lines, items or the tail of a block and leave a
plain marker; boundary markers belong to the template, which is never touched, so a cut cannot split or forge one.

Never cut (no step touches them): the user's goal, the plan feedback of a re-plan, the output-format rules, the safety text,
and the schemas of capabilities. The order of the steps is code, not config: a reorder could cut safety text.

The engine (`shrink`, `Cut`, `ShrinkResult`) and the text helpers are generic and live in the standalone `pai-prompts`
package (`pai_prompts.shrink`, PAI-FND-009); this module holds PAI's steps and runs the engine with PAI's token estimate.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from pai.llm.breakdown import estimate_tokens
from pai_prompts.shrink import (
    Cut,
    ShrinkResult,
    State,
    Step,
    cut_block,
    cuts_summary,
    first_sentence,
    keep_last_lines,
    shorten_lines,
)
from pai_prompts.shrink import shrink as _shrink

__all__ = [
    "Cut",
    "ShrinkResult",
    "State",
    "Step",
    "cut_block",
    "cuts_summary",
    "first_sentence",
    "keep_last_lines",
    "planner_steps",
    "reply_steps",
    "shorten_lines",
    "shrink",
]

HISTORY_LINE_CHARS = 150  # step "halve_history": the planner/reply history lines are 300 characters at most
HISTORY_KEEP_LINES = 4
SUMMARY_CHARS = 500  # the running summary (PAI-MEM-008) is the densest history text: it is cut last
MEMORY_CHARS = (1000, 500)  # planner; the reply's memory block is already 800 characters
REPLY_MEMORY_CHARS = (400,)
ATTACHMENT_CHARS = (6000, 1500)  # per attached file, tried in this order
RESULT_MIN_CHARS = 800  # tool-result block: halved down to this, every list item keeps a place (fit_json)


def shrink(
    state: State, steps: Sequence[Step], render: Callable[[State], str], *, need_tokens: int, scale: float = 1.0
) -> ShrinkResult:
    """``pai_prompts.shrink.shrink`` with PAI's token estimate (``pai.llm.breakdown.estimate_tokens``)."""
    return _shrink(state, steps, render, need_tokens=need_tokens, scale=scale, estimate=estimate_tokens)


# ── steps ───────────────────────────────────────────────────────────────


def _with(state: State, **changes: Any) -> State:
    return {**state, **changes}


def _history_lines(chars: int) -> Callable[[State], State | None]:
    def apply(st: State) -> State | None:
        new = shorten_lines(st.get("history", ""), chars)
        return None if new == st.get("history", "") else _with(st, history=new)

    return apply


def _history_last(n: int) -> Callable[[State], State | None]:
    def apply(st: State) -> State | None:
        new = keep_last_lines(st.get("history", ""), n)
        return None if new == st.get("history", "") else _with(st, history=new)

    return apply


def _memory(chars: int, marker: str = "[memory shortened]") -> Callable[[State], State | None]:
    def apply(st: State) -> State | None:
        new = cut_block(st.get("memory", ""), chars, marker)
        return None if new == st.get("memory", "") else _with(st, memory=new)

    return apply


def _summary(chars: int) -> Callable[[State], State | None]:
    def apply(st: State) -> State | None:
        new = cut_block(st.get("summary", ""), chars, "[summary shortened]")
        return None if new == st.get("summary", "") else _with(st, summary=new)

    return apply


def _drop_widened(st: State) -> State | None:
    """Back to what the first plan was shown plus only the capabilities the miss/feedback named (not their whole families)."""
    minimal, shown = st.get("minimal_shown"), st.get("shown")
    if not minimal or not shown or set(minimal) >= set(shown):
        return None
    return _with(st, shown={cid: shown[cid] for cid in minimal if cid in shown})


def _short_descriptions(st: State) -> State | None:
    shown = st.get("shown")
    if not shown:
        return None
    out: dict[str, Any] = {}
    changed = False
    for cid, entry in shown.items():
        desc = entry.get("description") if isinstance(entry, Mapping) else None
        short = first_sentence(desc) if isinstance(desc, str) else desc
        if short != desc:
            entry = {**entry, "description": short}
            changed = True
        out[cid] = entry
    return _with(st, shown=out) if changed else None


def _attachments(chars: int) -> Callable[[State], State | None]:
    def apply(st: State) -> State | None:
        items = st.get("attachments")
        if not items:
            return None
        out, changed = [], False
        for a in items:
            if len(a.text) > chars:
                a = replace(a, text=a.text[:chars].rstrip(), truncated=True)
                changed = True
            out.append(a)
        return _with(st, attachments=out) if changed else None

    return apply


def _results_smaller(st: State) -> State | None:
    """Re-fit the tool results into half the size; every list item keeps a place (result_block.fit_json)."""
    current = int(st.get("results_max") or 0)
    if not st.get("results") or current <= RESULT_MIN_CHARS:
        return None
    return _with(st, results_max=max(RESULT_MIN_CHARS, current // 2))


def planner_steps() -> list[Step]:
    return [
        ("drop_widened", "capabilities", _drop_widened),
        ("halve_history", "history", _history_lines(HISTORY_LINE_CHARS)),
        ("last_history", "history", _history_last(HISTORY_KEEP_LINES)),
        ("memory_1000", "memory", _memory(MEMORY_CHARS[0])),
        ("memory_500", "memory", _memory(MEMORY_CHARS[1])),
        ("short_descriptions", "capabilities", _short_descriptions),
        ("summary_500", "history", _summary(SUMMARY_CHARS)),
    ]


def reply_steps() -> list[Step]:
    return [
        ("attachments_6000", "attachments", _attachments(ATTACHMENT_CHARS[0])),
        ("attachments_1500", "attachments", _attachments(ATTACHMENT_CHARS[1])),
        ("results_smaller", "tool_data", _results_smaller),
        ("last_history", "history", _history_last(HISTORY_KEEP_LINES)),
        ("memory_400", "memory", _memory(REPLY_MEMORY_CHARS[0])),
        ("summary_500", "history", _summary(SUMMARY_CHARS)),
    ]
