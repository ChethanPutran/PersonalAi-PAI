"""Per-capability redaction for traces.

`redact()` hides secrets by key NAME everywhere (password, token...). Some values are private only for ONE
capability: the text `keyboard.type` types, the `content` `files.write` writes, what `files.read` returns. A
plugin manifest says so, and traces then show a placeholder instead of the value:

    "parameters": {"text": {"type": "string", "sensitive": true}}      # per parameter
    "sensitiveResult": true                                            # the capability's output

The rules are loaded from every manifest at startup (`load_manifest`) and also built in for plugins released before
the keys existed (`DEFAULTS`: released plugin versions are immutable). Only trace attributes are masked; the task
itself, the device and the audit log still get the real values.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterable, Iterator, Optional, Set, Tuple

MASK = "***hidden (sensitive)***"
REF_MASK = "***value from an earlier task***"

# Parameter names whose value came from another task's output (task references): traces show a placeholder, as they
# do for sensitive parameters. A context variable, so it follows the task through every await/create_task below it.
_referenced: ContextVar[frozenset] = ContextVar("pai_referenced_params", default=frozenset())


@contextmanager
def referenced_parameters(names: Iterable[str]) -> Iterator[None]:
    token = _referenced.set(frozenset(names))
    try:
        yield
    finally:
        _referenced.reset(token)

# capability id -> (sensitive parameter names, output is sensitive)
DEFAULTS: Dict[str, Tuple[Set[str], bool]] = {
    "keyboard.type": ({"text"}, False),
    "computer.type": ({"text"}, False),
    "clipboard.write": ({"text"}, False),
    "clipboard.read": (set(), True),
    "files.write": ({"content"}, False),
    "files.read": (set(), True),
    "contacts.search": (set(), True),
    "contacts.get": (set(), True),
}

_rules: Dict[str, Tuple[Set[str], bool]] = dict(DEFAULTS)


def register(capability: str, params: Set[str], result: bool) -> None:
    """Add what a manifest declares to the built-in rules (never removes a built-in one)."""
    old_p, old_r = _rules.get(capability, (set(), False))
    _rules[capability] = (old_p | set(params), old_r or result)


def load_manifest(manifest: Any) -> int:
    """Register the sensitive parameters/outputs declared by every capability of a plugin manifest."""
    n = 0
    for cap in getattr(manifest, "capabilities", None) or []:
        try:
            props = cap.parameters.properties
            names = {k for k, spec in props.items()
                     if getattr(spec, "sensitive", None) is True
                     or (getattr(spec, "model_extra", None) or {}).get("sensitive") is True}
            result = bool(getattr(cap, "sensitiveResult", False))
        except Exception:
            continue
        if names or result:
            register(cap.id, names, result)
            n += 1
    return n


def mask_parameters(capability: Optional[str], params: Any) -> Any:
    """`params` with the capability's sensitive parameters replaced by a placeholder (a copy; others untouched)."""
    names = _rules.get(capability or "", (set(), False))[0]
    referenced = _referenced.get()
    if not (names or referenced) or not isinstance(params, dict):
        return params
    return {k: (MASK if k in names and v not in (None, "") else REF_MASK if k in referenced else v)
            for k, v in params.items()}


def result_is_sensitive(capability: Optional[str]) -> bool:
    """True when the capability's output is declared private (so traces must not describe its content either)."""
    return bool(_rules.get(capability or "", (set(), False))[1])


def mask_result(capability: Optional[str], result: Any) -> Any:
    """The output, or a placeholder when the capability's output is declared sensitive (nothing to hide if empty)."""
    if not _rules.get(capability or "", (set(), False))[1] or result in (None, "", {}, []):
        return result
    return MASK


def reset() -> None:
    """Back to the built-in rules (tests)."""
    _rules.clear()
    _rules.update(DEFAULTS)
