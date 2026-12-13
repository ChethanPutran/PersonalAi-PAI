"""Post-execution verification: did the action produce what its manifest promised?

An executor that returns success only says the call went through. A capability can declare ``postconditions`` in its
manifest: small deterministic checks on its RESULT (no model, no I/O, no author-supplied regular expressions, so a
third-party manifest cannot cost the server time). ``verify_output`` returns every check that failed; the task manager
turns a failure into a ``verification_failed`` task failure (never retried: the same call gave the same kind of result,
the right recovery is repairing the input or replanning, see ``pai.tasks.failure``).

Checks (``path`` is a JSON pointer into the result, default ``""`` = the whole result):

| type        | passes when                                            | extra fields |
|-------------|--------------------------------------------------------|--------------|
| not_empty   | the value exists and is not null / "" / [] / {}        |              |
| has_field   | the pointer exists (even with a null value)            |              |
| min_items   | the value is a list with at least ``n`` items          | ``n``        |
| one_of      | the value equals one of ``values``                     | ``values``   |
| contains    | the value is text containing ``text``                  | ``text``     |
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

POSTCONDITION_TYPES = ("not_empty", "has_field", "min_items", "one_of", "contains")
MAX_MESSAGE = 300
_MISSING = object()


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    failures: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return "; ".join(self.failures)[:1000]


def _unescape(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def lookup(output: Any, path: str) -> Any:
    """The value at JSON pointer ``path`` or ``_MISSING``. ``""`` is the whole value; list items by index."""
    if path in ("", None):
        return output
    if not str(path).startswith("/"):
        return _MISSING
    cur = output
    for raw in str(path).split("/")[1:]:
        token = _unescape(raw)
        if isinstance(cur, dict):
            if token not in cur:
                return _MISSING
            cur = cur[token]
        elif isinstance(cur, list) and token.isdigit() and int(token) < len(cur):
            cur = cur[int(token)]
        else:
            return _MISSING
    return cur


def _empty(value: Any) -> bool:
    return (
        value is None
        or (isinstance(value, (str, list, dict, tuple, set)) and len(value) == 0)
        or (isinstance(value, str) and not value.strip())
    )


def _check(pc: dict[str, Any], output: Any) -> tuple[bool, str]:
    kind, path = pc.get("type"), pc.get("path") or ""
    where = f"result{path}" if path else "the result"
    value = lookup(output, path)
    if kind == "has_field":
        return value is not _MISSING, f"{where} is missing"
    if kind == "not_empty":
        return value is not _MISSING and not _empty(value), f"{where} is empty"
    if kind == "min_items":
        n = int(pc.get("n", 1))
        return (
            value is not _MISSING and isinstance(value, list) and len(value) >= n,
            f"{where} should have at least {n} item(s)",
        )
    if kind == "one_of":
        values = list(pc.get("values") or [])
        return value is not _MISSING and value in values, f"{where} should be one of {values}"
    if kind == "contains":
        text = str(pc.get("text", ""))
        return (value is not _MISSING and isinstance(value, str) and text in value, f"{where} should contain {text!r}")
    return False, f"unknown check {kind!r}"  # a manifest the schema let through: fail closed, say so


def verify_output(postconditions: Iterable[dict[str, Any]] | None, output: Any) -> VerificationResult:
    """Run every declared check on ``output``; the failures are plain sentences (the manifest's own ``message`` wins)."""
    failures: list[str] = []
    for pc in postconditions or []:
        try:
            ok, why = _check(pc, output)
        except Exception as exc:  # noqa: BLE001 - a malformed check must not crash the task: it fails the check
            ok, why = False, f"check {pc.get('type')!r} could not run ({type(exc).__name__})"
        if not ok:
            failures.append(str(pc.get("message") or why)[:MAX_MESSAGE])
    return VerificationResult(ok=not failures, failures=failures)
