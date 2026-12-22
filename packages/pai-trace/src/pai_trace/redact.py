"""Redaction of secrets and size limits for anything written to traces or logs."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

MAX_REDACT_DEPTH = 8
_PATTERNS = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "sk-***"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE), "Bearer ***"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{35}"), "AIza***"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "***JWT***"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "gh*_***"),  # GitHub tokens
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "xox*-***"),  # Slack tokens
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA***"),  # AWS access key id
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.DOTALL),
        "***PRIVATE KEY***",
    ),
    # password=..., token: ... inside free text (a log line, an error message)
    (
        re.compile(
            r"""(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret)"""
            r"""(["']?\s*[=:]\s*)("[^"]*"|'[^']*'|[^\s,;&]+)"""
        ),
        r"\1\2***",
    ),
]

# Keys whose STRING (or nested) value is hidden whatever it looks like. Matched on the normalised key (lower case,
# `-` as `_`): the exact names below, or a name ending in one of the suffixes (`db_password`, `x_api_key`, `session_cookie`).
# Numbers and booleans are never hidden, so `max_tokens` / `prompt_tokens` / `token_count` stay readable.
_SENSITIVE_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "password",
    "passwd",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "private_key",
    "client_secret",
    "session_token",
    "cookie",
    "set_cookie",
    "credentials",
    "credential",
    "bearer",
    "otp",
    "pin",
    "passphrase",
}
_SENSITIVE_SUFFIXES = (
    "_password",
    "_passwd",
    "_secret",
    "_api_key",
    "_apikey",
    "_token",
    "_cookie",
    "_credentials",
    "_private_key",
    "_passphrase",
    "_access_key",
)


def _sensitive_key(key: str) -> bool:
    k = key.lower().replace("-", "_")
    return k in _SENSITIVE_KEYS or k.endswith(_SENSITIVE_SUFFIXES)


def add_pattern(pattern: str | re.Pattern[str], replacement: str) -> None:
    """Add an application-specific secret shape to the text rules (idempotent: the same pattern is added once).

    Example: ``add_pattern(r"\\bmyapp_tok_[A-Za-z0-9]+", "myapp_tok_***")``. Added rules run before the built-in
    ``key=value`` rule, after the built-in token shapes.
    """
    compiled = re.compile(pattern) if isinstance(pattern, str) else pattern
    if any(existing.pattern == compiled.pattern and existing.flags == compiled.flags for existing, _ in _PATTERNS):
        return
    _PATTERNS.insert(len(_PATTERNS) - 1, (compiled, replacement))


def redact_text(text: str) -> str:
    if not text:
        return text
    for pat, repl in _PATTERNS:
        text = pat.sub(repl, text)
    return text


def redact(value: Any, _key: str = "", depth: int = 0) -> Any:
    if depth > MAX_REDACT_DEPTH:
        return "<depth-limit>"
    if _key and _sensitive_key(_key) and isinstance(value, (str, bytes, dict, list, tuple)):
        return "***"  # a secret under a telling key, even as a nested object
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact(v, str(k), depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, _key, depth + 1) for v in value]
    return value


_CUT_MARK = re.compile(r"…\[\+\d+(, full:[0-9a-f]{16})?\]$")


def truncate(value: Any, max_len: int = 4000, spill: Callable[[str], str | None] | None = None) -> Any:
    """Cut long strings to `max_len`. With `spill`, the full text is handed to it first (it returns a reference or
    None) and the marker carries that reference, `…[+N, full:REF]`, so a viewer can fetch the complete text."""
    if isinstance(value, str):
        if len(value) <= max_len or (len(value) <= max_len + 48 and _CUT_MARK.search(value)):
            return value  # short enough, or already cut once (do not cut the marker)
        ref = spill(value) if spill is not None else None
        extra = f", full:{ref}" if ref else ""
        return value[:max_len] + f"…[+{len(value) - max_len}{extra}]"
    if isinstance(value, dict):
        return {k: truncate(v, max_len, spill) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [truncate(v, max_len, spill) for v in value]
    return value
