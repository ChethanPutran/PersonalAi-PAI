"""Where in the application's own source an error was raised, as data a trace can follow.

A failed span records `code_refs`: the innermost frames of the exception's traceback that are inside one of the
configured source roots, innermost (where it was raised) first, as `{file, line, function}` with `file` written as
`<prefix>/<path inside the root>` (for example `src/myapp/jobs/runner.py`), so a reader can open it from the
repository root. Nothing else is taken from a frame: no source line, no local variable, no argument value, no absolute
path, no library frame.

No root is configured by default, so an application that never calls `configure_code_roots` records no refs:

    configure_code_roots({Path(myapp.__file__).parent: "src/myapp"})
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import TracebackType
from typing import Any

MAX_REFS = 6

# Resolved package directory -> prefix written in front of the path inside it. Most specific root first.
_roots: list[tuple[Path, str]] = []


def configure_code_roots(roots: Mapping[Path | str, str]) -> None:
    """Set which source folders count as "our code" (replaces any earlier setting; an empty mapping turns refs off).

    Each key is a folder (usually a package directory), each value the prefix the refs show for it.
    """
    resolved = [(Path(root).resolve(), prefix.rstrip("/")) for root, prefix in roots.items()]
    # A nested root (a sub-package mapped on its own) must win over the folder that contains it.
    _roots[:] = sorted(resolved, key=lambda item: len(item[0].parts), reverse=True)


def code_roots() -> dict[Path, str]:
    """The configured roots (a copy)."""
    return dict(_roots)


def _repo_path(filename: str) -> str | None:
    """`<prefix>/...` for a file inside a configured root, else None (a library, a script, a generated frame)."""
    if not _roots:
        return None
    try:
        path = Path(filename).resolve()
    except (ValueError, OSError):
        return None
    for root, prefix in _roots:
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        return f"{prefix}/{rel.as_posix()}" if prefix else rel.as_posix()
    return None


def code_refs(exc: BaseException | None, limit: int = MAX_REFS) -> list[dict[str, Any]]:
    """Our frames of `exc`'s traceback, innermost first (the first one is where it was raised). A chained cause is
    used when the exception itself carries none of our frames. Empty when there is no traceback."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        refs = _frames(exc.__traceback__, limit)
        if refs:
            return refs
        exc = exc.__cause__ or exc.__context__
    return []


def _frames(tb: TracebackType | None, limit: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    while tb is not None:
        path = _repo_path(tb.tb_frame.f_code.co_filename)
        if path:
            out.append({"file": path, "line": tb.tb_lineno, "function": tb.tb_frame.f_code.co_name})
        tb = tb.tb_next
    return list(reversed(out))[:limit]


def origin_text(refs: list[dict[str, Any]]) -> str | None:
    """`src/myapp/jobs/runner.py:498 in run_job` for the innermost ref, else None."""
    if not refs:
        return None
    r = refs[0]
    return f"{r['file']}:{r['line']} in {r['function']}"
