"""Cheap checks between the model's words and the real file: invented quotes are dropped, near-duplicates are merged."""

from __future__ import annotations

import re

from .models import Finding, severity_rank

_WS = re.compile(r"\s+")
MIN_QUOTE = 6
WINDOW = 80


def _norm(s: str) -> str:
    return _WS.sub(" ", s).strip()


def quote_in_file(file_text: str, quote: str, line: int, window: int = WINDOW) -> bool:
    """True when ``quote`` (whitespace-insensitive, line-number prefixes ignored) occurs within ``window`` lines of ``line``."""
    q = _norm(re.sub(r"(?m)^\s*\d+:\s?", "", quote))
    if len(q) < MIN_QUOTE:
        return False
    lines = file_text.splitlines()
    lo, hi = max(0, line - 1 - window), min(len(lines), line + window)
    return q in _norm("\n".join(lines[lo:hi]))


NEAR_LINES = 8  # findings further apart than this many lines are never the same finding
SIMILAR_WORD_RATIO = 0.6  # share of the shorter claim's words the other claim must contain


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]{4,}", s.lower())}


def similar(a: Finding, b: Finding) -> bool:
    if a.path != b.path or abs(a.line - b.line) > NEAR_LINES:
        return False
    wa, wb = _words(a.claim), _words(b.claim)
    return bool(wa and wb and len(wa & wb) / min(len(wa), len(wb)) >= SIMILAR_WORD_RATIO)


def add_deduped(found: list[Finding], new: Finding) -> bool:
    """Add ``new`` unless a similar finding exists; then keep the more severe one. Returns True when the list changed."""
    for i, old in enumerate(found):
        if old.id == new.id or similar(old, new):
            if severity_rank(new.severity) < severity_rank(old.severity):
                found[i] = new
                return True
            return False
    found.append(new)
    return True


def dedupe(findings: list[Finding]) -> list[Finding]:
    """The list with near-duplicates merged (a resumed run re-reads findings from disk)."""
    out: list[Finding] = []
    for f in findings:
        add_deduped(out, f)
    return out
