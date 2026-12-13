"""Finding the files to review, safely: everything stays inside the root, secrets are never listed, binary and huge files are skipped."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Sequence
from functools import lru_cache
from pathlib import Path

from .models import ReviewConfig, ReviewError

SECRET_VALUE = re.compile(
    r"(?i)((?:password|passwd|secret|api[_-]?key|token|authorization)\s*[:=]\s*)(['\"]?)[^\s'\",]{6,}"
)
KEY_LIKE = re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_.-]{10,}|AIza[0-9A-Za-z_-]{20,})\b")


def mask_secrets(text: str) -> str:
    """Secret-looking values never reach a model or a report."""
    return KEY_LIKE.sub("[redacted]", SECRET_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text))


@lru_cache(maxsize=512)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE)


def matches_any(rel: str, patterns: Iterable[str]) -> bool:
    return any(_glob_regex(p).match(rel) for p in patterns)


def resolve_root(root: str, allowed_roots: Sequence[str] | None = None) -> Path:
    """The review root as a real directory, inside one of ``allowed_roots`` when those are given."""
    try:
        p = Path(root).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        raise ReviewError(f"cannot use {root!r} as the root: {exc}") from exc
    if not p.is_dir():
        raise ReviewError(f"the root {str(p)!r} is not a folder")
    if allowed_roots:
        ok = []
        for a in allowed_roots:
            try:
                ok.append(Path(a).expanduser().resolve())
            except (OSError, RuntimeError):
                continue
        if not any(p == a or a in p.parents for a in ok):
            raise ReviewError(
                f"the root {str(p)!r} is outside the folders allowed for review ({', '.join(str(a) for a in ok) or 'none'})"
            )
    return p


def _inside(root: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(root)
        return True
    except (ValueError, OSError):
        return False


def is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return b"\0" in fh.read(4096)
    except OSError:
        return True


def discover(config: ReviewConfig, root: Path) -> tuple[list[str], bool]:
    """(relative POSIX paths of the files to review, whether ``max_files`` cut the list). Symlinks are never followed."""
    starts: list[Path] = []
    for raw in config.paths or ("",):
        rel = str(raw).strip().strip("/")
        if ".." in Path(rel).parts or Path(rel).is_absolute():
            raise ReviewError(f"path {raw!r} must be inside the root")
        p = (root / rel) if rel else root
        if p.is_symlink() or not _inside(root, p):
            raise ReviewError(f"path {raw!r} is outside the root or a symlink")
        if not p.exists():
            raise ReviewError(f"path {raw!r} does not exist under the root")
        starts.append(p)
    found: list[str] = []
    seen: set[str] = set()
    truncated = False
    for start in starts:
        if start.is_file():
            walk: Iterable[tuple[str, list[str], list[str]]] = [(str(start.parent), [], [start.name])]
        else:
            walk = os.walk(start, followlinks=False)
        for dirpath, dirnames, filenames in walk:
            d = Path(dirpath)
            rel_dir = d.relative_to(root).as_posix() if d != root else ""
            dirnames[:] = sorted(
                n
                for n in dirnames
                if not (d / n).is_symlink() and not matches_any(f"{rel_dir}/{n}/_".lstrip("/"), config.exclude)
            )
            for name in sorted(filenames):
                f = d / name
                rel = f"{rel_dir}/{name}".lstrip("/")
                if (
                    rel in seen
                    or f.is_symlink()
                    or not matches_any(rel, config.include)
                    or matches_any(rel, config.exclude)
                ):
                    continue
                try:
                    if f.stat().st_size > config.max_file_bytes or f.stat().st_size == 0:
                        continue
                except OSError:
                    continue
                if is_binary(f):
                    continue
                seen.add(rel)
                found.append(rel)
                if len(found) >= config.max_files:
                    return sorted(found), True
    return sorted(found), truncated


def read_text(root: Path, rel: str, *, mask: bool = True) -> str:
    """One file's text (UTF-8 with replacement), only when it is a plain file inside the root."""
    p = root / rel
    if ".." in Path(rel).parts or p.is_symlink() or not _inside(root, p) or not p.is_file():
        raise ReviewError(f"{rel!r} is not a readable file inside the root")
    text = p.read_text(encoding="utf-8", errors="replace")
    return mask_secrets(text) if mask else text
