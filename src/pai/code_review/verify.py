"""The second look at a finding: read the whole enclosing function and the other uses of its name, then ask for a verdict."""

from __future__ import annotations

import ast
import asyncio
import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .files import read_text
from .llm import LLM
from .models import Finding
from .parse import parse_verdict
from .prompts import RETRY_NOTE, VERIFY_SYSTEM, verify_user

MAX_WINDOW_LINES = 200
MAX_REFS = 12
MAX_REF_FILES = 600
MAX_CACHED_FILES = 64
logger = logging.getLogger(__name__)


class VerifyError(RuntimeError):
    """The check could not be done (model down, no answer). The finding stays unchecked."""


@dataclass
class Verdict:
    verdict: str
    reason: str = ""
    failing_input: str = ""


class Verifier(Protocol):
    async def verify(self, finding: Finding) -> Verdict: ...


class RepoView:
    """Read-only helpers over the files of one review, for the checks. Never writes, never leaves the root."""

    def __init__(self, root: Path, files: list[str]) -> None:
        self.root, self.files = root, files
        self._cache: dict[str, str] = {}

    def text(self, rel: str) -> str:
        if rel not in self._cache:
            if len(self._cache) >= MAX_CACHED_FILES:
                self._cache.pop(next(iter(self._cache)))
            self._cache[rel] = read_text(self.root, rel)
        return self._cache[rel]

    def enclosing(self, rel: str, line: int) -> tuple[int, int, str, str]:
        """(start, end, code, name) of the smallest function containing ``line`` (Python), else a window of lines around it."""
        text = self.text(rel)
        lines = text.splitlines()
        if rel.endswith(".py"):
            try:
                tree = ast.parse(text)
            except (SyntaxError, ValueError, RecursionError):
                tree = None
            if tree is not None:
                best = None
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        a = min([node.lineno] + [d.lineno for d in node.decorator_list])
                        b = node.end_lineno or node.lineno
                        if a <= line <= b and (best is None or (b - a) < (best[1] - best[0])):
                            best = (a, b, node.name)
                if best:
                    a, b, name = best
                    b = min(b, a + MAX_WINDOW_LINES - 1)
                    return a, b, "\n".join(lines[a - 1 : b]), name
        a = max(1, line - 60)
        b = min(len(lines), line + 60)
        return a, b, "\n".join(lines[a - 1 : b]), ""

    def references(self, name: str, skip_path: str = "", skip_line: int = 0) -> list[str]:
        if not re.fullmatch(r"[A-Za-z_]\w{2,}", name or ""):
            return []
        word = re.compile(rf"\b{re.escape(name)}\b")
        out: list[str] = []
        for rel in self.files[:MAX_REF_FILES]:
            try:
                for n, ln in enumerate(self.text(rel).splitlines(), 1):
                    if word.search(ln) and not (rel == skip_path and n == skip_line):
                        out.append(f"{rel}:{n} {ln.strip()[:140]}")
                        if len(out) >= MAX_REFS:
                            return out
            except Exception as exc:  # noqa: BLE001 - an unreadable file only means fewer references
                logger.debug("code review: cannot read %s for references: %s", rel, exc)
                continue
        return out

    def tests_note(self, rel: str) -> str:
        stem = Path(rel).stem
        tests = [f for f in self.files if re.search(r"(^|/)(tests?|spec)(/|_)|test_|_test\.", f) and stem in f]
        return (
            f"Test files named after this module: {', '.join(tests[:4])}."
            if tests
            else "No test file named after this module was found among the reviewed files."
        )


class DirectVerifier:
    """Works on any repository: gathers its own context from the files and asks the model. No tools, no server."""

    def __init__(self, llm: LLM, repo: RepoView, *, max_tokens: int = 900) -> None:
        self.llm, self.repo, self.max_tokens = llm, repo, max_tokens

    async def verify(self, f: Finding) -> Verdict:
        a, _b, code, name = await asyncio.to_thread(self.repo.enclosing, f.path, f.line)
        refs = await asyncio.to_thread(self.repo.references, name, f.path, a) if name else []
        user = verify_user(f, code, a, refs, self.repo.tests_note(f.path))
        reply = await self.llm.complete(VERIFY_SYSTEM, user, max_tokens=self.max_tokens)
        v = parse_verdict(reply)
        if v["verdict"] == "unsure" and not v["reason"].strip():
            reply = await self.llm.complete(VERIFY_SYSTEM, user + RETRY_NOTE, max_tokens=self.max_tokens)
            v = parse_verdict(reply)
        return Verdict(v["verdict"], v["reason"], v["failing_input"])


ADMIN_QUESTION = """Verify a suspected defect in the source code. Use your tools: read the whole function (read_symbol), check who calls it (find_references) and whether a test covers it (tests_for).

File: {path}, near line {line}. Category {category}, severity {severity}.
Claim: {claim}
Why: {why}
Quoted code: {quote}

Decide if it is a REAL defect: YES only if you can name a concrete input or state that makes the code fail. NO if it is handled elsewhere or only style. UNSURE if you could not tell.
End your answer with exactly these lines:
VERDICT: YES|NO|UNSURE
REASON: one or two sentences
FAILING_INPUT: the input/state, or none"""


class AdminAIVerifier:
    """Hands each finding to an assistant that has code tools (PAI's Admin AI). ``ask(question)`` is an async generator of
    events ``{"type": "answer", "text": ...}`` / ``{"type": "error", "message": ...}``; the engine knows nothing else about it."""

    def __init__(self, ask: Callable[[str], AsyncIterator[dict[str, Any]]], *, timeout: float = 240.0) -> None:
        self.ask, self.timeout = ask, timeout

    async def _answer(self, question: str) -> str:
        async for ev in self.ask(question):
            if ev.get("type") == "answer":
                return str(ev.get("text") or "")
            if ev.get("type") == "error":
                raise VerifyError(str(ev.get("message") or "the assistant failed")[:200])
        raise VerifyError("the assistant gave no answer")

    async def verify(self, f: Finding) -> Verdict:
        q = ADMIN_QUESTION.format(
            path=f.path,
            line=f.line,
            category=f.category,
            severity=f.severity,
            claim=f.claim[:300],
            why=f.why[:400],
            quote=f.quote[:300].replace("{", "(").replace("}", ")"),
        )
        try:
            text = await asyncio.wait_for(self._answer(q), timeout=self.timeout)
        except TimeoutError as exc:
            raise VerifyError("the assistant ran out of time") from exc
        v = parse_verdict(text)
        return Verdict(v["verdict"], v["reason"], v["failing_input"])
