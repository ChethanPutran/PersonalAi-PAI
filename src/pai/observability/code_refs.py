"""Where in PAI's own source an error was raised, as data a trace (and the admin AI) can follow.

A failed span records `code_refs`: the innermost frames of the exception's traceback that are inside the `pai` package,
innermost (where it was raised) first, as `{file, line, function}` with `file` RELATIVE TO THE REPOSITORY ROOT
(`src/pai/planning/dag_scheduler.py`), exactly the form `admin_ai`'s `read_source` takes. Nothing else is taken from a
frame: no source line, no local variable, no argument value, no absolute path, no library frame. Pure functions.
"""
from __future__ import annotations

from pathlib import Path
from types import TracebackType
from typing import Any, Dict, List, Optional

_PKG = Path(__file__).resolve().parents[1]            # .../src/pai
MAX_REFS = 6


def _repo_path(filename: str) -> Optional[str]:
    """`src/pai/...` for a file inside the pai package, else None (a library, a script, a generated frame)."""
    try:
        rel = Path(filename).resolve().relative_to(_PKG)
    except (ValueError, OSError):
        return None
    return f"src/pai/{rel.as_posix()}"


def code_refs(exc: Optional[BaseException], limit: int = MAX_REFS) -> List[Dict[str, Any]]:
    """The pai frames of `exc`'s traceback, innermost first (the first one is where it was raised). A chained cause is
    used when the exception itself carries no pai frame. Empty when there is no traceback."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        refs = _frames(exc.__traceback__, limit)
        if refs:
            return refs
        exc = exc.__cause__ or exc.__context__
    return []


def _frames(tb: Optional[TracebackType], limit: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    while tb is not None:
        path = _repo_path(tb.tb_frame.f_code.co_filename)
        if path:
            out.append({"file": path, "line": tb.tb_lineno, "function": tb.tb_frame.f_code.co_name})
        tb = tb.tb_next
    return list(reversed(out))[:limit]


def origin_text(refs: List[Dict[str, Any]]) -> Optional[str]:
    """`src/pai/planning/dag_scheduler.py:498 in _resolve_task_references` for the innermost ref, else None."""
    if not refs:
        return None
    r = refs[0]
    return f"{r['file']}:{r['line']} in {r['function']}"
