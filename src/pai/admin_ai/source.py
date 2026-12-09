"""Read-only access to PAI's own source, so the admin AI can propose a code change grounded in the real lines.

Two tools: `search_code` and `read_source`. They only READ files under a fixed allow-list of source folders; they never
write, execute or import anything. The assistant PROPOSES a change as text (a diff the administrator reviews and applies
through the normal PR flow); nothing here, or anywhere in `admin_ai`, can apply it. Secrets are out of reach: only source
suffixes under the allow-list are readable, secret-looking file names are refused, and secret-looking values on a line are
masked. File contents are untrusted DATA like every tool result (comments in a file cannot give the model orders).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

SOURCE_DIRS = ("src/pai", "device/src", "prompts", "plugin_registry/plugins", "frontend/lib", "tests", "docs")
SOURCE_FILES = ("config/config.yaml", "config/models.yaml", "CLAUDE.md", "pyproject.toml")
SUFFIXES = {".py", ".j2", ".yaml", ".yml", ".json", ".md", ".js", ".mjs", ".css", ".html", ".dart", ".toml", ".kt"}
SKIP_PARTS = {"__pycache__", "node_modules", ".git", ".venv", "vendor", "build", ".dart_tool"}
SECRET_NAME = re.compile(r"(^\.env|secret|credential|private|\.pem$|\.key$|id_rsa|token\.json$|overrides\.yaml$)", re.I)
SECRET_VALUE = re.compile(r"(?i)((?:password|passwd|secret|api[_-]?key|token|authorization)\s*[:=]\s*)(['\"]?)[^\s'\",]{6,}")
KEY_LIKE = re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_.-]{10,}|AIza[0-9A-Za-z_-]{20,})\b")

MAX_LINES = 160
MAX_CHARS = 7000
MAX_MATCHES = 20
MAX_FILES_SCANNED = 4000
MAX_FILE_BYTES = 400_000


class SourceError(ValueError):
    """A wrong call (path outside the source folders, unknown file). The message goes back to the model."""


def mask(line: str) -> str:
    return KEY_LIKE.sub("[redacted]", SECRET_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", line))


class SourceReader:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def _allowed(self, p: Path) -> bool:
        try:
            rel = p.resolve().relative_to(self.root)
        except ValueError:
            return False
        s = rel.as_posix()
        if SKIP_PARTS & set(rel.parts) or SECRET_NAME.search(rel.name) or p.suffix not in SUFFIXES:
            return False
        return s in SOURCE_FILES or any(s == d or s.startswith(d + "/") for d in SOURCE_DIRS)

    def _file(self, path: Any) -> Path:
        raw = str(path or "").strip().lstrip("/")
        if not raw or ".." in Path(raw).parts:
            raise SourceError("path is required and must be relative to the repository root, e.g. src/pai/planning/planner.py")
        p = self.root / raw
        if not p.is_file() or not self._allowed(p):
            raise SourceError(f"{raw!r} is not a readable source file (allowed: {', '.join(SOURCE_DIRS)}; "
                              "secret files and other file types are not readable)")
        return p

    def read(self, args: Dict[str, Any]) -> Dict[str, Any]:
        p = self._file(args.get("path"))
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start") or 1))
        end = min(len(lines), int(args.get("end") or start + MAX_LINES - 1), start + MAX_LINES - 1)
        out, size = [], 0
        for i in range(start, end + 1):
            row = f"{i}: {mask(lines[i - 1])}"
            size += len(row) + 1
            if size > MAX_CHARS:
                end = i - 1
                break
            out.append(row)
        return {"path": p.relative_to(self.root).as_posix(), "total_lines": len(lines), "start": start, "end": end,
                "more_after": end < len(lines), "code": "\n".join(out)}

    def search(self, args: Dict[str, Any]) -> Dict[str, Any]:
        q = str(args.get("query") or "").strip()
        if len(q) < 3:
            raise SourceError("query must be at least 3 characters (a name, an error message, a capability id)")
        base = str(args.get("path") or "").strip().strip("/")
        if ".." in Path(base).parts:
            raise SourceError("path must be inside the repository")
        roots = [self.root / base] if base else [self.root / d for d in SOURCE_DIRS] + [self.root / f for f in SOURCE_FILES]
        words = q.lower().split()
        needle, hits, scanned = q.lower(), [], 0
        phrase_hits = self._scan(roots, lambda t: needle in t)
        # No line has the whole phrase: fall back to lines containing every word (a description is not an exact string).
        found, truncated = phrase_hits if phrase_hits[0] or len(words) < 2 else self._scan(roots, lambda t: all(w in t for w in words))
        return {"query": q, "matches": found, "truncated": truncated}

    def _scan(self, roots, match) -> tuple:
        hits, scanned = [], 0
        for r in roots:
            for p in ([r] if r.is_file() else sorted(r.rglob("*")) if r.is_dir() else []):
                if not p.is_file() or not self._allowed(p):
                    continue
                scanned += 1
                if scanned > MAX_FILES_SCANNED:
                    break
                try:
                    if p.stat().st_size > MAX_FILE_BYTES:
                        continue
                    for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if match(line.lower()):
                            hits.append({"path": p.relative_to(self.root).as_posix(), "line": n, "text": mask(line.strip())[:200]})
                            if len(hits) >= MAX_MATCHES:
                                return hits, True
                except OSError:
                    continue
        return hits, False
