"""Splitting a file into model-sized chunks: on function/class boundaries for Python, at blank lines for everything else."""

from __future__ import annotations

import ast

from .models import Chunk

Segment = tuple[int, int]  # 1-based inclusive line range
MAX_CONTEXT_LINES = 40


def _size(lines: list[str], a: int, b: int) -> int:
    return sum(len(x) + 1 for x in lines[a - 1 : b])


def _hard_split(lines: list[str], a: int, b: int, limit: int) -> list[Segment]:
    """Cut a range that is too big into pieces under ``limit`` characters, preferring to break at a blank line."""
    out, start = [], a
    while start <= b:
        size, end, last_blank = 0, start, None
        while end <= b:
            size += len(lines[end - 1]) + 1
            if size > limit and end > start:
                break
            if not lines[end - 1].strip():
                last_blank = end
            end += 1
        stop = end - 1
        if stop < b and last_blank and last_blank - start >= max(1, (stop - start) // 2):
            stop = last_blank
        out.append((start, stop))
        start = stop + 1
    return out


def _pack(segments: list[Segment], lines: list[str], limit: int) -> list[Segment]:
    chunks: list[Segment] = []
    cur: list[int] | None = None
    for a, b in segments:
        if _size(lines, a, b) > limit:
            parts = _hard_split(lines, a, b, limit)
        else:
            parts = [(a, b)]
        for pa, pb in parts:
            if cur and _size(lines, cur[0], pb) <= limit and pa == cur[1] + 1:
                cur[1] = pb
            else:
                if cur:
                    chunks.append((cur[0], cur[1]))
                cur = [pa, pb]
    if cur:
        chunks.append((cur[0], cur[1]))
    return chunks


def _python_segments(tree: ast.Module, n_lines: int, lines: list[str], limit: int) -> list[Segment]:
    nodes = list(tree.body)
    raw: list[Segment] = []
    for node in nodes:
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        raw.append((start, node.end_lineno or node.lineno))
    segs: list[Segment] = []
    prev_end = 0
    for node, (start, end) in zip(nodes, raw, strict=False):
        start = prev_end + 1  # comments and blank lines above a statement belong to it
        if isinstance(node, ast.ClassDef) and _size(lines, start, end) > limit and node.body:
            members = []
            for m in node.body:
                members.append(m.end_lineno or m.lineno)
            cursor = start
            for me in members:  # the header travels with the first member; comments above a member belong to it
                segs.append((cursor, me))
                cursor = me + 1
            if cursor <= end:
                segs.append((cursor, end))
        else:
            segs.append((start, end))
        prev_end = end
    if prev_end < n_lines:
        segs.append((prev_end + 1, n_lines))
    return segs


def _imports_context(tree: ast.Module, lines: list[str]) -> str:
    rows: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            rows.extend(lines[node.lineno - 1 : (node.end_lineno or node.lineno)])
        if len(rows) >= MAX_CONTEXT_LINES:
            break
    return "\n".join(rows[:MAX_CONTEXT_LINES])


def _symbols(tree: ast.Module | None, a: int, b: int) -> tuple[str, ...]:
    if tree is None:
        return ()
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and a <= node.lineno <= b:
            names.append(node.name)
    return tuple(names[:12])


def split_file(path: str, text: str, chunk_chars: int) -> list[Chunk]:
    """The chunks of one file. Never raises: a file that does not parse is split by lines."""
    lines = text.splitlines()
    if not lines:
        return []
    tree: ast.Module | None = None
    if path.endswith((".py", ".pyi")):
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            tree = None
    if tree is not None:
        segments = _python_segments(tree, len(lines), lines, chunk_chars)
    else:
        segments = [(1, len(lines))]
    context = _imports_context(tree, lines) if tree is not None else ""
    out: list[Chunk] = []
    for a, b in _pack(segments, lines, chunk_chars):
        out.append(
            Chunk(
                path=path,
                start=a,
                end=b,
                text="\n".join(lines[a - 1 : b]),
                context=context if a > 1 else "",
                symbols=_symbols(tree, a, b),
            )
        )
    return out
