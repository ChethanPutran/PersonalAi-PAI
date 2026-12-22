"""Prompt shrinking: give up the least valuable text first, in a fixed order, until a prompt fits.

The caller keeps the prompt's parts in a small dict (``State``) and a ``render(state) -> prompt`` function that rebuilds
the prompt from them (including any safety inspection, so everything that reaches the model was checked AFTER it was cut).
A step takes the state and returns a shortened copy, or ``None`` when it has nothing left to cut. ``shrink`` applies the
steps in order, skips a step that does not make the rendered prompt smaller, and stops as soon as enough tokens are saved.
No model call, no I/O: the same input gives the same cuts.

Which parts may be cut, and in what order, is the application's decision: it builds the list of steps (the helpers below
cut whole lines, items or the tail of a block and leave a plain marker). Text that must never be cut (instructions,
safety rules, output format) simply has no step.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

State = dict[str, Any]
Step = tuple[str, str, Callable[[State], State | None]]  # (step name, prompt part, apply)
TokenEstimator = Callable[[str], int]

CHARS_PER_TOKEN = 4  # a common rule of thumb for English; exact counts need the model's tokenizer
MIN_SCALE = 0.5  # a smaller provider/estimate ratio would make the target unreachable


def estimate_tokens(text: str | None) -> int:
    """About 4 characters per token (the default estimator)."""
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


@dataclass(frozen=True)
class Cut:
    """One step that was applied: which part it shortened and how many (estimated) tokens it saved."""

    part: str  # "history", "memory", "capabilities", ...
    step: str  # "halve_history", "drop_widened", ...
    tokens_saved: int


@dataclass(frozen=True)
class ShrinkResult:
    """The state to render, the cuts made, and whether the target was reached."""

    state: State
    cuts: tuple[Cut, ...]
    reached: bool
    tokens_before: int
    tokens_after: int


def shrink(
    state: State,
    steps: Sequence[Step],
    render: Callable[[State], str],
    *,
    need_tokens: int,
    scale: float = 1.0,
    estimate: TokenEstimator = estimate_tokens,
) -> ShrinkResult:
    """Apply ``steps`` in order until the rendered prompt is ``need_tokens`` smaller.

    ``need_tokens`` is in the provider's units; ``scale`` converts our estimate to them (reported / estimated).
    ``estimate`` counts the tokens of a rendered prompt. Returns the state to render, what was cut, and whether it was
    enough.
    """
    prompt = render(state)
    before = estimate(prompt)
    target = before - math.ceil(max(1, need_tokens) / max(scale, MIN_SCALE))
    cuts: list[Cut] = []
    now = before
    for name, part, apply in steps:
        candidate = apply(state)
        if candidate is None:
            continue
        rendered = render(candidate)
        size = estimate(rendered)
        if size >= now:  # it did not help: keep the text as it was
            continue
        cuts.append(Cut(part, name, now - size))
        state, now = candidate, size
        if now <= target:
            return ShrinkResult(state, tuple(cuts), True, before, now)
    return ShrinkResult(state, tuple(cuts), now <= target, before, now)


def cuts_summary(result: ShrinkResult) -> dict[str, Any]:
    """Trace attributes for one shrink: what was cut and by how much."""
    return {
        "reached": result.reached,
        "tokens_before": result.tokens_before,
        "tokens_after": result.tokens_after,
        "cuts": [f"{c.part}:{c.step}:-{c.tokens_saved}" for c in result.cuts],
    }


# ── text helpers (pure) ──────────────────────────────────────────────────

NEAR_LINE_END = 0.6  # cut_block ends at a newline found in the last 40% of the kept text


def shorten_lines(text: str, max_chars: int) -> str:
    """Every line cut to ``max_chars`` (with an ellipsis); text with no long line is returned as is."""
    if not text:
        return text
    lines = text.split("\n")
    if all(len(line) <= max_chars for line in lines):
        return text
    return "\n".join(line if len(line) <= max_chars else line[:max_chars].rstrip() + "…" for line in lines)


def keep_last_lines(text: str, n: int, marker: str = "[earlier messages omitted]") -> str:
    """The last ``n`` lines (the newest messages); a marker line says the start is missing."""
    if not text:
        return text
    lines = text.split("\n")
    if len(lines) <= n:
        return text
    return "\n".join([marker, *lines[-n:]])


def cut_block(text: str, max_chars: int, marker: str = "[shortened]") -> str:
    """The start of ``text`` up to ``max_chars``, ended at a line boundary when one is near, plus a marker."""
    if not text or len(text) <= max_chars:
        return text
    head = text[:max_chars]
    nl = head.rfind("\n")
    if nl > max_chars * NEAR_LINE_END:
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
