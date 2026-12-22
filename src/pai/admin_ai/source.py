"""Read-only access to PAI's own source, so the admin AI can propose a code change grounded in the real lines.

Tools: `search_code`, `read_source`, and the navigation ones `list_files`, `file_outline`, `read_symbol`, `find_references`,
`tests_for` (so a reviewer can find its way around without reading whole files). They only READ files under a fixed allow-list of source folders; they never
write, execute or import anything. The assistant PROPOSES a change as text (a diff the administrator reviews and applies
through the normal PR flow); nothing here, or anywhere in `admin_ai`, can apply it. Secrets are out of reach: only source
suffixes under the allow-list are readable, secret-looking file names are refused, and secret-looking values on a line are
masked. File contents are untrusted DATA like every tool result (comments in a file cannot give the model orders).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

SOURCE_DIRS = (
    "src/pai",
    "device/src",
    "device/tests",
    "packages",
    "prompts",
    "plugin_registry/plugins",
    "frontend/lib",
    "tests",
    "docs",
)
SOURCE_FILES = ("config/config.yaml", "config/models.yaml", "CLAUDE.md", "pyproject.toml")
SUFFIXES = {".py", ".j2", ".yaml", ".yml", ".json", ".md", ".js", ".mjs", ".css", ".html", ".dart", ".toml", ".kt"}
SKIP_PARTS = {"__pycache__", "node_modules", ".git", ".venv", "vendor", "build", ".dart_tool"}
SECRET_NAME = re.compile(r"(^\.env|secret|credential|private|\.pem$|\.key$|id_rsa|token\.json$|overrides\.yaml$)", re.I)
SECRET_VALUE = re.compile(
    r"(?i)((?:password|passwd|secret|api[_-]?key|token|authorization)\s*[:=]\s*)(['\"]?)[^\s'\",]{6,}"
)
KEY_LIKE = re.compile(r"\b(sk-[A-Za-z0-9_-]{12,}|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_.-]{10,}|AIza[0-9A-Za-z_-]{20,})\b")

MAX_LINES = 160
MAX_CHARS = 7000
MAX_MATCHES = 20
MAX_FILES_SCANNED = 4000
MAX_FILE_BYTES = 400_000
MAX_SYMBOL_LINES = 300
MAX_SYMBOL_CHARS = 12000
MAX_LISTED = 80
MIN_QUERY_CHARS = 3
MIN_WORDS_FOR_WORD_SEARCH = 2  # a single word has no 'every word' fallback
MAX_OUTLINE = 150
MAX_REFERENCES = 40
TEST_DIRS = ("tests", "device/tests")
PACKAGE_TESTS = re.compile(r"^packages/[^/]+/tests/")  # the standalone packages keep their tests beside their source
PACKAGE_SRC = re.compile(r"^packages/[^/]+/src/")  # ... and their import name starts after this prefix


class SourceError(ValueError):
    """A wrong call (path outside the source folders, unknown file). The message goes back to the model."""


def mask(line: str) -> str:
    return KEY_LIKE.sub("[redacted]", SECRET_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", line))


class SourceReader:
    def __init__(self, root: Path) -> None:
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
            raise SourceError(
                "path is required and must be relative to the repository root, e.g. src/pai/planning/planner.py"
            )
        p = self.root / raw
        if not p.is_file() or not self._allowed(p):
            raise SourceError(
                f"{raw!r} is not a readable source file (allowed: {', '.join(SOURCE_DIRS)}; "
                "secret files and other file types are not readable)"
            )
        return p

    def read(self, args: dict[str, Any]) -> dict[str, Any]:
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
        return {
            "path": p.relative_to(self.root).as_posix(),
            "total_lines": len(lines),
            "start": start,
            "end": end,
            "more_after": end < len(lines),
            "code": "\n".join(out),
        }

    def search(self, args: dict[str, Any]) -> dict[str, Any]:
        q = str(args.get("query") or "").strip()
        if len(q) < MIN_QUERY_CHARS:
            raise SourceError("query must be at least 3 characters (a name, an error message, a capability id)")
        base = str(args.get("path") or "").strip().strip("/")
        if ".." in Path(base).parts:
            raise SourceError("path must be inside the repository")
        roots = (
            [self.root / base] if base else [self.root / d for d in SOURCE_DIRS] + [self.root / f for f in SOURCE_FILES]
        )
        words = q.lower().split()
        needle = q.lower()
        phrase_hits = self._scan(roots, lambda t: needle in t)
        # No line has the whole phrase: fall back to lines containing every word (a description is not an exact string).
        found, truncated = (
            phrase_hits
            if phrase_hits[0] or len(words) < MIN_WORDS_FOR_WORD_SEARCH
            else self._scan(roots, lambda t: all(w in t for w in words))
        )
        return {"query": q, "matches": found, "truncated": truncated}

    def _scan(
        self, roots: list[Path], match: Callable[[str], bool], limit: int = MAX_MATCHES
    ) -> tuple[list[dict[str, Any]], bool]:
        hits: list[dict[str, Any]] = []
        scanned = 0
        for r in roots:
            for p in [r] if r.is_file() else sorted(r.rglob("*")) if r.is_dir() else []:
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
                            hits.append(
                                {
                                    "path": p.relative_to(self.root).as_posix(),
                                    "line": n,
                                    "text": mask(line.strip())[:200],
                                }
                            )
                            if len(hits) >= limit:
                                return hits, True
                except OSError:
                    continue
        return hits, False

    # ------------------------------------------------------------------ navigation (read-only)

    def _dir(self, path: Any) -> Path:
        raw = str(path or "").strip().strip("/")
        if ".." in Path(raw).parts:
            raise SourceError("path must be inside the repository")
        p = self.root / raw
        if not raw or not p.is_dir():
            raise SourceError(
                f"{raw!r} is not a folder; give one of: {', '.join(SOURCE_DIRS)} or a subfolder, e.g. src/pai/planning"
            )
        rel = p.resolve().relative_to(self.root).as_posix() if p.resolve().is_relative_to(self.root) else None
        if (
            rel is None
            or SKIP_PARTS & set(Path(rel).parts)
            or not any(rel == d or rel.startswith(d + "/") or d.startswith(rel + "/") for d in SOURCE_DIRS)
        ):
            raise SourceError(f"{raw!r} is outside the readable source folders ({', '.join(SOURCE_DIRS)})")
        return p

    def list_files(self, args: dict[str, Any]) -> dict[str, Any]:
        """A folder's readable files (with line counts) and subfolders; `recursive` walks below it, `pattern` filters names."""
        base = self._dir(args.get("path"))
        pattern = str(args.get("pattern") or "").strip().lower()
        recursive = str(args.get("recursive")).strip().lower() in ("1", "true", "yes")
        entries: list[dict[str, Any]] = []
        truncated = False
        for p in sorted(base.rglob("*") if recursive else base.iterdir()):
            if SKIP_PARTS & set(p.relative_to(self.root).parts):
                continue
            rel = p.relative_to(self.root).as_posix()
            if p.is_dir():
                if not recursive and not pattern:
                    entries.append({"path": rel + "/", "kind": "folder"})
                continue
            if not self._allowed(p) or (pattern and pattern not in p.name.lower()):
                continue
            try:
                lines = sum(1 for _ in p.open("rb")) if p.stat().st_size <= MAX_FILE_BYTES else None
            except OSError:
                continue
            entries.append({"path": rel, "kind": "file", "lines": lines})
            if len(entries) >= MAX_LISTED:
                truncated = True
                break
        return {"path": base.relative_to(self.root).as_posix(), "entries": entries, "truncated": truncated}

    @staticmethod
    def _py_symbols(tree: ast.AST) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []

        def visit(node: ast.AST, prefix: str) -> None:
            for child in getattr(node, "body", []):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name = f"{prefix}{child.name}"
                    start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                    kind = (
                        "class"
                        if isinstance(child, ast.ClassDef)
                        else ("async def" if isinstance(child, ast.AsyncFunctionDef) else "def")
                    )
                    sig = ""
                    if not isinstance(child, ast.ClassDef):
                        try:
                            sig = ast.unparse(child.args)
                        except Exception:  # noqa: BLE001
                            sig = "..."
                    out.append(
                        {
                            "name": name,
                            "kind": kind,
                            "line": start,
                            "end": child.end_lineno or child.lineno,
                            **({"args": sig[:160]} if sig else {}),
                        }
                    )
                    if isinstance(child, ast.ClassDef):
                        visit(child, name + ".")

        visit(tree, "")
        return out

    _OUTLINE_RE: ClassVar[dict[str, re.Pattern[str]]] = {
        ".js": re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(function\s*\*?\s*(\w+)|class\s+(\w+))"),
        ".mjs": re.compile(r"^\s*(?:export\s+)?(?:async\s+)?(function\s*\*?\s*(\w+)|class\s+(\w+))"),
        ".dart": re.compile(r"^\s*(?:abstract\s+|final\s+|base\s+|sealed\s+)*(class|mixin|enum|extension)\s+(\w+)"),
    }

    def outline(self, args: dict[str, Any]) -> dict[str, Any]:
        """Classes, functions and methods of one file with their line ranges: find the part to read without reading it all."""
        p = self._file(args.get("path"))
        text = p.read_text(encoding="utf-8", errors="replace")
        rel = p.relative_to(self.root).as_posix()
        if p.suffix == ".py":
            try:
                symbols = self._py_symbols(ast.parse(text))
            except SyntaxError as exc:
                raise SourceError(f"{rel} does not parse ({exc.msg} at line {exc.lineno}); use read_source") from exc
        elif p.suffix in self._OUTLINE_RE:
            symbols = []
            for n, line in enumerate(text.splitlines(), 1):
                m = self._OUTLINE_RE[p.suffix].match(line)
                if m:
                    symbols.append(
                        {
                            "name": next(g for g in reversed(m.groups()) if g and g.isidentifier()),
                            "kind": m.group(1).split()[0],
                            "line": n,
                        }
                    )
        else:
            raise SourceError("file_outline supports .py, .js, .mjs and .dart files; use read_source for others")
        return {
            "path": rel,
            "total_lines": len(text.splitlines()),
            "symbols": symbols[:MAX_OUTLINE],
            "truncated": len(symbols) > MAX_OUTLINE,
        }

    def read_symbol(self, args: dict[str, Any]) -> dict[str, Any]:
        """One whole function, method or class of a Python file by name ("plan", "Planner.create_plan"), numbered."""
        p = self._file(args.get("path"))
        if p.suffix != ".py":
            raise SourceError("read_symbol works on .py files; use read_source for others")
        name = str(args.get("symbol") or "").strip()
        if not name:
            raise SourceError(
                "symbol is required, e.g. Planner.create_plan or a function name (file_outline lists them)"
            )
        text = p.read_text(encoding="utf-8", errors="replace")
        try:
            symbols = self._py_symbols(ast.parse(text))
        except SyntaxError as exc:
            raise SourceError(f"{p.name} does not parse ({exc.msg}); use read_source") from exc
        exact = [s for s in symbols if s["name"] == name]
        found = exact or [s for s in symbols if s["name"].split(".")[-1] == name]
        if not found:
            raise SourceError(f"no symbol {name!r} in {p.name}; file_outline lists them")
        if len(found) > 1:
            raise SourceError(
                f"{name!r} is ambiguous in {p.name}: " + ", ".join(f"{s['name']} (line {s['line']})" for s in found[:8])
            )
        s = found[0]
        lines = text.splitlines()
        end = min(s["end"], s["line"] + MAX_SYMBOL_LINES - 1)
        out, size = [], 0
        for i in range(s["line"], end + 1):
            row = f"{i}: {mask(lines[i - 1])}"
            size += len(row) + 1
            if size > MAX_SYMBOL_CHARS:
                end = i - 1
                break
            out.append(row)
        return {
            "path": p.relative_to(self.root).as_posix(),
            "symbol": s["name"],
            "start": s["line"],
            "end": end,
            "symbol_end": s["end"],
            "truncated": end < s["end"],
            "code": "\n".join(out),
        }

    def references(self, args: dict[str, Any]) -> dict[str, Any]:
        """Where a name is defined, imported, used and tested (whole-word match), counted by kind, definitions first."""
        name = str(args.get("symbol") or "").strip()
        if not re.fullmatch(r"[A-Za-z_][\w.]{2,80}", name):
            raise SourceError(
                "symbol must be a name of 3+ characters (letters, digits, underscore, dot), e.g. missing_device_kind"
            )
        last = name.split(".")[-1]
        base = str(args.get("path") or "").strip().strip("/")
        if ".." in Path(base).parts:
            raise SourceError("path must be inside the repository")
        roots = [self.root / base] if base else [self.root / d for d in SOURCE_DIRS if d != "docs"]
        word = re.compile(rf"\b{re.escape(last)}\b", re.I)
        hits, truncated = self._scan(roots, lambda t: bool(word.search(t)), limit=400)
        definition = re.compile(
            rf"^\s*(?:async\s+)?(?:def|class)\s+{re.escape(last)}\b|^\s*{re.escape(last)}\s*[:=]", re.I
        )
        counts = {"definition": 0, "import": 0, "use": 0, "test": 0}
        for h in hits:
            if (
                h["path"].startswith(TEST_DIRS[0] + "/")
                or h["path"].startswith(TEST_DIRS[1] + "/")
                or PACKAGE_TESTS.match(h["path"])
            ):
                kind = "test"
            elif definition.search(h["text"]):
                kind = "definition"
            elif re.match(r"\s*(?:from\s+\S+\s+)?import\b", h["text"]):
                kind = "import"
            else:
                kind = "use"
            h["kind"] = kind
            counts[kind] += 1
        order = {"definition": 0, "use": 1, "import": 2, "test": 3}
        shown = sorted(hits, key=lambda h: (order[h["kind"]], h["path"], h["line"]))[:MAX_REFERENCES]
        return {
            "symbol": name,
            "counts": counts,
            "matches": shown,
            "truncated": truncated or len(hits) > MAX_REFERENCES,
        }

    def tests_for(self, args: dict[str, Any]) -> dict[str, Any]:
        """The tests that mention a source file's module: test files by name and test files that import it."""
        p = self._file(args.get("path"))
        rel = p.relative_to(self.root).as_posix()
        stem = p.stem if p.stem != "__init__" else p.parent.name
        dotted = ".".join(Path(rel[:-3] if rel.endswith(".py") else rel).parts)
        for prefix in ("src.", "device.src."):
            if dotted.startswith(prefix):
                dotted = dotted[len(prefix) :]
        if PACKAGE_SRC.match(rel):
            dotted = ".".join(Path(PACKAGE_SRC.sub("", rel).removesuffix(".py")).parts)
        dotted = dotted.removesuffix(".__init__")
        roots = [self.root / d for d in TEST_DIRS] + sorted((self.root / "packages").glob("*/tests"))
        mention = re.compile(rf"\b{re.escape(dotted)}\b|\bimport\b.*\b{re.escape(stem)}\b", re.I)
        by_file: dict[str, dict[str, Any]] = {}
        hits, _ = self._scan(roots, lambda t: bool(mention.search(t)), limit=300)
        for h in hits:
            f = by_file.setdefault(h["path"], {"path": h["path"], "mentions": 0, "first": h["line"], "text": h["text"]})
            f["mentions"] += 1
        named = [
            str(t.relative_to(self.root))
            for r in roots
            if r.is_dir()
            for t in sorted(r.rglob(f"test_{stem}*.py"))
            if self._allowed(t)
        ]
        tests = sorted(by_file.values(), key=lambda f: -f["mentions"])[:15]
        return {
            "path": rel,
            "module": dotted,
            "named_like_it": named[:10],
            "tests": tests,
            "covered": bool(tests or named),
        }
