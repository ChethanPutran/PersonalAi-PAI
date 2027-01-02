"""A document as sections (heading + text), and a summary of a long one that does not fit a single model call.

Every reader in ``formats`` yields Markdown-like text (``# heading`` lines, ``[page N]`` markers for PDFs), so one splitter
serves all of them. The model gets the sections with their headings (what the author structured), never a blind cut.
Text from a document is untrusted DATA: it only ever goes to the model inside ``summarize_text``'s boundary block.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_PAGE = re.compile(r"^\[page (\d+)\]\s*$")
MAX_PARTS = 8  # model calls for one document at most (plus one to combine)
_HEADINGS = 200  # characters for the lines "## Part 3" between the answers


@dataclass
class Section:
    heading: str
    level: int
    text: str
    page: int | None = None

    def render(self) -> str:
        head = ("#" * max(1, self.level) + " " + self.heading + "\n") if self.heading else ""
        page = f"[page {self.page}]\n" if self.page and not self.heading else ""
        return (head + page + self.text).strip()

    def as_dict(self, limit: int = 0) -> dict[str, Any]:
        t = self.text if not limit or len(self.text) <= limit else self.text[:limit]
        out: dict[str, Any] = {"heading": self.heading, "level": self.level, "chars": len(self.text), "text": t}
        if self.page:
            out["page"] = self.page
        if limit and len(self.text) > limit:
            out["truncated"] = True
        return out


def split_sections(text: str) -> list[Section]:
    """Sections by Markdown headings, or one per page for a PDF. Text before the first heading is a section with no heading."""
    out: list[Section] = []
    cur = Section("", 1, "")
    buf: list[str] = []
    page: int | None = None
    in_code = False

    def close() -> None:
        cur.text = "\n".join(buf).strip()
        if cur.heading or cur.text:
            out.append(Section(cur.heading, cur.level, cur.text, cur.page))

    for line in text.replace("\r\n", "\n").split("\n"):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        m_page = None if in_code else _PAGE.match(line)
        m_head = None if in_code else _HEADING.match(line)
        if m_page:
            close()
            page = int(m_page.group(1))
            cur, buf = Section(f"Page {page}", 1, "", page), []
        elif m_head:
            close()
            cur, buf = Section(m_head.group(2), len(m_head.group(1)), "", page), []
        else:
            buf.append(line)
    close()
    return out


def outline(sections: list[Section]) -> list[dict[str, Any]]:
    return [
        {
            "heading": s.heading or "(start)",
            "level": s.level,
            "chars": len(s.text),
            **({"page": s.page} if s.page else {}),
        }
        for s in sections
    ]


def pack(sections: list[Section], budget: int) -> list[str]:
    """Group consecutive sections into pieces of at most ``budget`` characters. A section bigger than the budget is cut
    on paragraph boundaries and keeps its heading on every piece."""
    pieces: list[str] = []
    cur: list[str] = []
    size = 0

    def flush() -> None:
        nonlocal cur, size
        if cur:
            pieces.append("\n\n".join(cur))
        cur, size = [], 0

    for s in sections:
        body = s.render()
        if len(body) <= budget:
            if size + len(body) + 2 > budget:
                flush()
            cur.append(body)
            size += len(body) + 2
            continue
        flush()
        head = ("#" * s.level + " " + s.heading + " (continued)\n") if s.heading else ""
        part = ""
        for para in re.split(r"\n\s*\n", s.text):
            while len(para) > budget - len(head):  # one huge paragraph
                room = max(budget - len(head), 200)
                if part:
                    pieces.append((head + part).strip())
                    part = ""
                line_end = para.rfind("\n", room // 2, room)  # a line of a log stays in one piece
                end = line_end + 1 if line_end > 0 else room
                pieces.append((head + para[:end]).strip())
                para = para[end:]
            if part and len(part) + len(para) + 2 > budget - len(head):
                pieces.append((head + part).strip())
                part = ""
            part = f"{part}\n\n{para}" if part else para
        if part.strip():
            pieces.append((head + part).strip())
    flush()
    return [p for p in pieces if p.strip()]


Summarize = Callable[[str, str], Awaitable[dict[str, Any]]]  # (text, instruction) -> {"text": ...}


async def summarize_sections(
    text: str,
    instruction: str,
    summarize: Summarize,
    *,
    budget: int = 24_000,
    max_parts: int = MAX_PARTS,
    parallel: int = 3,
) -> dict[str, Any]:
    """One call when the document fits, otherwise a summary per piece and then one call that combines them."""
    sections = split_sections(text) or [Section("", 1, text.strip())]
    pieces = pack(sections, budget)
    if len(pieces) <= 1:
        r = await summarize(pieces[0] if pieces else text, instruction)
        return {**r, "parts": 1, "sections": len(sections)}
    used, dropped = pieces[:max_parts], max(0, len(pieces) - max_parts)
    sem = asyncio.Semaphore(parallel)

    async def one(i: int, piece: str) -> str:
        async with sem:
            r = await summarize(
                piece,
                f"This is part {i} of {len(used)} of a longer text. Answer for this part only, for a reader who will "
                "combine the parts: keep names, figures, dates, decisions and the headings' topics. "
                + (f"Overall request: {instruction}" if instruction else "Summarize it."),
            )
            found: str = r["text"]
            return found[: (budget - _HEADINGS) // len(used)]  # together they are read in one call

    parts = await asyncio.gather(*(one(i + 1, p) for i, p in enumerate(used)))
    joined = "\n\n".join(f"## Part {i + 1}\n{t}" for i, t in enumerate(parts))
    final = await summarize(
        joined,
        (instruction or "Summarize the whole document: what it is about, the main points and anything notable.")
        + " The text holds the answers for the consecutive parts of one longer text. Give one answer for the whole of it, "
        "and add up numbers that count the same thing in different parts.",
    )
    return {
        "text": final["text"],
        "input_chars": len(text),
        "read_chars": min(len(text), sum(map(len, used))) if dropped else len(text),
        "parts": len(used),
        "sections": len(sections),
        "truncated": dropped > 0,
        **({"parts_not_read": dropped} if dropped else {}),
    }
