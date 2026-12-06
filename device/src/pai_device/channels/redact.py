"""Redaction on the device, BEFORE a line leaves it (design section 9, item 5). Three additive layers:

1. built-in defaults (below);
2. per-device patterns: the ``redactPatterns`` setting of the Files plugin on this device;
3. optional per-channel extras (``redact_extra`` in ``channel.open``).

The merged list only ever grows: a request can add patterns, it can never remove or weaken layers 1 and 2. An invalid
per-device or per-channel pattern **refuses the channel** (fail closed) instead of silently dropping protection.
Redaction reduces accidents; it is not a guarantee (any program can print a secret in a shape no pattern knows).
"""
from __future__ import annotations

import re
from typing import Any, List, Optional, Sequence, Tuple

from ..watch.checks import SpecError, compile_patterns

REDACTED = "[REDACTED]"
REDACTED_KEY_BLOCK = "[REDACTED private key]"

_VALUE = r"""("[^"]*"|'[^']*'|[^\s,;]+)"""
_NOT_A_NUMBER = r"(?!\d+(?:\.\d+)?(?![\w.]))"        # max_tokens=512 is not a secret; tokens=abc123 might be
_KEYWORDS = r"(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|authorization|credential)"

# (pattern, replacement)
_BUILTIN: List[Tuple["re.Pattern[str]", str]] = [
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 " + REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), REDACTED),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), REDACTED),
    (re.compile(r"(?i)\b([A-Za-z0-9_.-]*" + _KEYWORDS + r"s?)(\s*[=:]\s*)" + _NOT_A_NUMBER + _VALUE),
     r"\1\2" + REDACTED),
]
_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")

MAX_DEVICE_PATTERNS = 20
MAX_EXTRA_PATTERNS = 10


class RedactError(ValueError):
    """A configured redaction pattern is unusable. The message is plain words for the user."""


class Redactor:
    """Stateful per channel: a private-key block spans several lines."""

    def __init__(self, extra: Sequence["re.Pattern[str]"] = ()) -> None:
        self._extra = list(extra)
        self._in_key = False

    def apply(self, line: str) -> str:
        if self._in_key:
            if _KEY_END.search(line):
                self._in_key = False
            return REDACTED_KEY_BLOCK
        if _KEY_BEGIN.search(line):
            self._in_key = not _KEY_END.search(line)         # BEGIN and END on one line: nothing carries over
            return REDACTED_KEY_BLOCK
        for pattern, repl in _BUILTIN:
            line = pattern.sub(repl, line)
        for pattern in self._extra:
            line = pattern.sub(REDACTED, line)
        return line


def build_redactor(device_patterns: Optional[Any], extra_patterns: Optional[Sequence[str]]) -> Redactor:
    """Layers 2 and 3 compiled with the watch pattern bounds; layer 1 is always on."""
    compiled: List["re.Pattern[str]"] = []
    for raw, what, limit in ((device_patterns, "the redaction patterns set on this device", MAX_DEVICE_PATTERNS),
                             (extra_patterns, "the extra redaction patterns of this request", MAX_EXTRA_PATTERNS)):
        if raw in (None, []):
            continue
        if not isinstance(raw, (list, tuple)) or len(raw) > limit:
            raise RedactError(f"{what}: at most {limit} patterns")
        try:
            items = list(raw)
            for i in range(0, len(items), 10):                # the shared compiler takes at most 10 at a time
                compiled.extend(compile_patterns(items[i:i + 10], what))
        except SpecError as exc:
            raise RedactError(str(exc)) from None
    return Redactor(compiled)
