"""Failure context: the last lines of a watched log, kept when the job fails or exits (opt-in, design 8.2).

Same protection as a live channel: the Files plugin's folder rules and the channel redactor (built-ins, the device's
own `redactPatterns`), run BEFORE anything leaves the device. Bounded: the last `lines` lines (max 50), 4 KiB per line,
16 KiB in all.
"""
from __future__ import annotations

import os
import re
from typing import Any, Callable, Dict, List, Optional

from ..channels.redact import REDACTED_KEY_BLOCK, RedactError, build_redactor

MAX_LINES = 50
MAX_LINE_BYTES = 4096
MAX_TOTAL_BYTES = 16 * 1024
WINDOW_BYTES = 64 * 1024            # how far back from the end we look (redaction needs the lines before the tail too)
MAX_RAW_LINE = 16 * 1024            # a longer line is cut BEFORE the patterns run, so a pattern cannot be made slow
_SPLIT = re.compile(r"[\r\n]+")
# The window can start inside a private key (its body is plain base64 and has no BEGIN line in view).
_KEY_BODY = re.compile(r"^[A-Za-z0-9+/]{60,}={0,2}$")


def _lines(path: str) -> List[str]:
    size = os.stat(path).st_size
    start = max(0, size - WINDOW_BYTES)
    with open(path, "rb") as f:
        f.seek(start)
        text = f.read(size - start).decode("utf-8", "replace")
    parts = [p[:MAX_RAW_LINE] for p in _SPLIT.split(text) if p]
    if start > 0 and parts:
        parts = parts[1:]                                      # the first line is probably cut in half
    return parts


def capture_failure_context(path: str, lines: int, *, refusal: Callable[[str], Optional[str]],
                            device_patterns: Optional[Any]) -> Dict[str, Any]:
    """``{"lines": [...]}`` or ``{"note": why it was not captured}``. Never raises."""
    why = refusal(path)
    if why:
        return {"note": f"not saved: {why}"}
    try:
        redactor = build_redactor(device_patterns, None)
    except RedactError as exc:
        return {"note": f"not saved: {exc}"}                   # fail closed: no protection, no lines
    try:
        raw = _lines(path)
    except OSError as exc:
        return {"note": f"not saved: cannot read the log ({exc.strerror or exc})"}
    # Redact the whole window in order (a key block spans lines), THEN take the tail.
    out: List[str] = []
    leading = True
    for line in raw:
        if leading and _KEY_BODY.match(line):
            out.append(REDACTED_KEY_BLOCK)
            continue
        leading = False
        out.append(redactor.apply(line))
    chosen: List[str] = []
    total = 0
    for line in reversed(out[-max(1, min(int(lines), MAX_LINES)):]):
        text = line.encode("utf-8")[:MAX_LINE_BYTES].decode("utf-8", "ignore")
        size = len(text.encode("utf-8"))
        if total + size > MAX_TOTAL_BYTES:
            break
        chosen.append(text)
        total += size
    chosen.reverse()
    return {"lines": chosen}
