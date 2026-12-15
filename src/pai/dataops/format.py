"""Pure text building behind ``text.format``: one fixed template, ``{name}`` placeholders, named values.

Why it exists: several results ("github.com: reachable, pypi.org: ...") had no way into ONE text parameter, so the
model wrote the text itself and the plan was turned into a question (design PAI-ORCH-034, C3). The template is written
in the plan; every value is a literal or a reference to an earlier result. Formatting is deliberately tiny (the same
rule as ``text.render_list``): a placeholder is ``{name}`` and nothing else, no attribute access, indexing or format
spec, so a value can never reach anything but itself. A list is rendered as ``text.render_list`` renders it; an object
is refused (reference one field of it). Every limit is reported (``truncated``), never silent.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field

from pai.textlist.render import render_list

FORMAT_ID = "text.format"
DEFAULT_MAX_CHARS = 8_000
HARD_MAX_CHARS = 20_000
MAX_VALUE_CHARS = 4_000  # one value; a longer one is cut with an ellipsis and reported
MAX_TEMPLATE_CHARS = 2_000
MAX_VALUES = 8  # the most references one task may hold (planning/references.py MAX_REFS_PER_TASK)
#: parameters of text.format that are not values
RESERVED_NAMES = frozenset({"template", "max_chars", "values"})

PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]+")  # keeps tab and newline
_LINE_BREAKS = re.compile(r"\s*[\r\n]+\s*")


class FormatResult(BaseModel):
    """What ``text.format`` returns (mirrored by OUTPUT in builtins.py)."""

    text: str
    chars: int = Field(description="length of text")
    truncated: bool = Field(default=False, description="true when a value or the whole text was cut")
    truncated_values: list[str] = Field(default_factory=list, description="names of the values that were cut")


def placeholders(template: str) -> list[str]:
    """The distinct placeholder names in a template, in order."""
    return list(dict.fromkeys(m.group(1) for m in PLACEHOLDER.finditer(template)))


def _clip(text: str, limit: int) -> tuple[str, bool]:
    return (text, False) if len(text) <= limit else (text[: max(limit - 1, 0)] + "…", True)


def _alone_on_its_line(template: str, name: str) -> bool:
    """A placeholder that is the whole of its template line may hold several lines (a file's text, a rendered list)."""
    return any(line.strip() == f"{{{name}}}" for line in template.splitlines())


def _render_value(name: str, value: object, *, multiline: bool) -> str:
    if value is None:
        raise ValueError(f"value {name!r} is empty.")
    if isinstance(value, dict):
        raise ValueError(
            f"value {name!r} is an object; reference ONE field of it (for example /first/name), not the whole object."
        )
    if isinstance(value, list):
        text = render_list(value).text  # one line per item, capped, exactly as text.render_list does
    elif isinstance(value, str):
        text = value
    elif isinstance(value, bool | int | float):
        text = json.dumps(value)
    else:
        raise ValueError(f"value {name!r} is not text, a number, true/false or a list.")
    text = _CONTROL.sub(" ", text)
    if not multiline:
        text = _LINE_BREAKS.sub(" ", text).strip()
    return text


def _bounded(value: object, default: int, hard: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return default
    return min(value, hard)


def format_text(template: object, values: dict[str, object], *, max_chars: object = None) -> FormatResult:
    """Fill `template` with `values`. Raises ValueError for an unusable template or a value that cannot be text."""
    if not isinstance(template, str) or not template.strip():
        raise ValueError("`template` is the text to build, with {name} placeholders.")
    if len(template) > MAX_TEMPLATE_CHARS:
        raise ValueError(f"`template` is longer than {MAX_TEMPLATE_CHARS} characters.")
    names = placeholders(template)
    unknown = [n for n in names if n not in values]
    unused = [n for n in values if n not in names]
    if unknown:
        raise ValueError(f"the template names {unknown} but no value is given for them.")
    if unused:
        raise ValueError(f"values {unused} are given but the template never uses them.")
    limit = _bounded(max_chars, DEFAULT_MAX_CHARS, HARD_MAX_CHARS)

    rendered: dict[str, str] = {}
    cut: list[str] = []
    for name in names:
        text, was_cut = _clip(
            _render_value(name, values[name], multiline=_alone_on_its_line(template, name)), MAX_VALUE_CHARS
        )
        rendered[name] = text
        if was_cut:
            cut.append(name)
    # One pass over the TEMPLATE only: a value that itself contains "{x}" is never expanded again.
    out = PLACEHOLDER.sub(lambda m: rendered[m.group(1)], template)
    out, whole_cut = _clip(out, limit)
    return FormatResult(text=out, chars=len(out), truncated=bool(cut) or whole_cut, truncated_values=cut)


def format_values(params: dict[str, Any]) -> dict[str, object]:
    """The named values of a text.format call: every parameter that is not a setting."""
    return {k: v for k, v in params.items() if k not in RESERVED_NAMES}
