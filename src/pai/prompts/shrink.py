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
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from pai.llm.breakdown import estimate_tokens

State = Dict[str, Any]
Step = Tuple[str, str, Callable[[State], Optional[State]]]       # (step name, prompt part, apply)

HISTORY_LINE_CHARS = 150          # step "halve_history": the planner/reply history lines are 300 characters at most
HISTORY_KEEP_LINES = 4
SUMMARY_CHARS = 500               # the running summary (PAI-MEM-008) is the densest history text: it is cut last
MEMORY_CHARS = (1000, 500)        # planner; the reply's memory block is already 800 characters
REPLY_MEMORY_CHARS = (400,)
ATTACHMENT_CHARS = (6000, 1500)   # per attached file, tried in this order
RESULT_MIN_CHARS = 800            # tool-result block: halved down to this, every list item keeps a place (fit_json)


@dataclass(frozen=True)
class Cut:
    part: str            # "history", "memory", "capabilities", ...
    step: str            # "halve_history", "drop_widened", ...
    tokens_saved: int


@dataclass(frozen=True)
class ShrinkResult:
    state: State
    cuts: Tuple[Cut, ...]
    reached: bool
    tokens_before: int
    tokens_after: int


def shrink(state: State, steps: Sequence[Step], render: Callable[[State], str], *, need_tokens: int,
           scale: float = 1.0) -> ShrinkResult:
    """Apply `steps` in order until the rendered prompt is `need_tokens` smaller (in the provider's units; `scale` converts
    our estimate to them: reported / estimated). Returns the state to render, what was cut, and whether it was enough."""
    prompt = render(state)
    before = estimate_tokens(prompt)
    target = before - math.ceil(max(1, need_tokens) / max(scale, 0.5))
    cuts: List[Cut] = []
    now = before
    for name, part, apply in steps:
        candidate = apply(state)
        if candidate is None:
            continue
        rendered = render(candidate)
        size = estimate_tokens(rendered)
        if size >= now:                              # it did not help: keep the text as it was
            continue
        cuts.append(Cut(part, name, now - size))
        state, now = candidate, size
        if now <= target:
            return ShrinkResult(state, tuple(cuts), True, before, now)
    return ShrinkResult(state, tuple(cuts), now <= target, before, now)


# ── text helpers (pure) ──────────────────────────────────────────────────

def shorten_lines(text: str, max_chars: int) -> str:
    """Every line cut to `max_chars` (with an ellipsis); text with no long line is returned as is."""
    if not text:
        return text
    lines = text.split("\n")
    if all(len(line) <= max_chars for line in lines):
        return text
    return "\n".join(line if len(line) <= max_chars else line[:max_chars].rstrip() + "…" for line in lines)


def keep_last_lines(text: str, n: int, marker: str = "[earlier messages omitted]") -> str:
    """The last `n` lines (the newest messages); a marker line says the start is missing."""
    if not text:
        return text
    lines = text.split("\n")
    if len(lines) <= n:
        return text
    return "\n".join([marker, *lines[-n:]])


def cut_block(text: str, max_chars: int, marker: str = "[shortened]") -> str:
    """The start of `text` up to `max_chars`, ended at a line boundary when one is near, plus a marker."""
    if not text or len(text) <= max_chars:
        return text
    head = text[:max_chars]
    nl = head.rfind("\n")
    if nl > max_chars * 0.6:
        head = head[:nl]
    return head.rstrip() + "\n" + marker


def first_sentence(text: str, limit: int = 160) -> str:
    """The first sentence of a description (names, parameters and schemas are never shortened, only prose)."""
    if not text:
        return text
    flat = " ".join(text.split())
    for i, ch in enumerate(flat):
        if ch in ".!?" and (i + 1 == len(flat) or flat[i + 1] == " "):
            return flat[: i + 1]
        if i >= limit:
            return flat[:limit].rstrip() + "…"
    return flat


# ── steps ───────────────────────────────────────────────────────────────

def _with(state: State, **changes: Any) -> State:
    return {**state, **changes}


def _history_lines(chars: int) -> Callable[[State], Optional[State]]:
    def apply(st: State) -> Optional[State]:
        new = shorten_lines(st.get("history", ""), chars)
        return None if new == st.get("history", "") else _with(st, history=new)
    return apply


def _history_last(n: int) -> Callable[[State], Optional[State]]:
    def apply(st: State) -> Optional[State]:
        new = keep_last_lines(st.get("history", ""), n)
        return None if new == st.get("history", "") else _with(st, history=new)
    return apply


def _memory(chars: int, marker: str = "[memory shortened]") -> Callable[[State], Optional[State]]:
    def apply(st: State) -> Optional[State]:
        new = cut_block(st.get("memory", ""), chars, marker)
        return None if new == st.get("memory", "") else _with(st, memory=new)
    return apply


def _summary(chars: int) -> Callable[[State], Optional[State]]:
    def apply(st: State) -> Optional[State]:
        new = cut_block(st.get("summary", ""), chars, "[summary shortened]")
        return None if new == st.get("summary", "") else _with(st, summary=new)
    return apply


def _drop_widened(st: State) -> Optional[State]:
    """Back to what the first plan was shown plus only the capabilities the miss/feedback named (not their whole families)."""
    minimal, shown = st.get("minimal_shown"), st.get("shown")
    if not minimal or not shown or set(minimal) >= set(shown):
        return None
    return _with(st, shown={cid: shown[cid] for cid in minimal if cid in shown})


def _short_descriptions(st: State) -> Optional[State]:
    shown = st.get("shown")
    if not shown:
        return None
    out: Dict[str, Any] = {}
    changed = False
    for cid, entry in shown.items():
        desc = entry.get("description") if isinstance(entry, Mapping) else None
        short = first_sentence(desc) if isinstance(desc, str) else desc
        if short != desc:
            entry = {**entry, "description": short}
            changed = True
        out[cid] = entry
    return _with(st, shown=out) if changed else None


def _attachments(chars: int) -> Callable[[State], Optional[State]]:
    def apply(st: State) -> Optional[State]:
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


def _results_smaller(st: State) -> Optional[State]:
    """Re-fit the tool results into half the size; every list item keeps a place (result_block.fit_json)."""
    current = int(st.get("results_max") or 0)
    if not st.get("results") or current <= RESULT_MIN_CHARS:
        return None
    return _with(st, results_max=max(RESULT_MIN_CHARS, current // 2))


def planner_steps() -> List[Step]:
    return [
        ("drop_widened", "capabilities", _drop_widened),
        ("halve_history", "history", _history_lines(HISTORY_LINE_CHARS)),
        ("last_history", "history", _history_last(HISTORY_KEEP_LINES)),
        ("memory_1000", "memory", _memory(MEMORY_CHARS[0])),
        ("memory_500", "memory", _memory(MEMORY_CHARS[1])),
        ("short_descriptions", "capabilities", _short_descriptions),
        ("summary_500", "history", _summary(SUMMARY_CHARS)),
    ]


def reply_steps() -> List[Step]:
    return [
        ("attachments_6000", "attachments", _attachments(ATTACHMENT_CHARS[0])),
        ("attachments_1500", "attachments", _attachments(ATTACHMENT_CHARS[1])),
        ("results_smaller", "tool_data", _results_smaller),
        ("last_history", "history", _history_last(HISTORY_KEEP_LINES)),
        ("memory_400", "memory", _memory(REPLY_MEMORY_CHARS[0])),
        ("summary_500", "history", _summary(SUMMARY_CHARS)),
    ]


def cuts_summary(result: ShrinkResult) -> Dict[str, Any]:
    """Trace attributes for one shrink: what was cut and by how much."""
    return {
        "reached": result.reached, "tokens_before": result.tokens_before, "tokens_after": result.tokens_after,
        "cuts": [f"{c.part}:{c.step}:-{c.tokens_saved}" for c in result.cuts],
    }
