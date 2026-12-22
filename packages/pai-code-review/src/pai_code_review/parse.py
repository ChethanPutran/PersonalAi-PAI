"""Reading what the model sent back. Model output is untrusted and often imperfect: fenced, wrapped in prose, truncated."""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator
from typing import Any

from .models import CATEGORIES, SEVERITIES, Chunk

_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)
_DECODER = json.JSONDecoder()


def _clean(text: str) -> str:
    return _THINK.sub("", text or "").strip()


def iter_objects(text: str) -> Iterator[Any]:
    """Every complete JSON object found in ``text``, in order, skipping anything that does not parse (a truncated tail,
    prose between objects)."""
    i = 0
    while True:
        i = text.find("{", i)
        if i < 0:
            return
        try:
            obj, end = _DECODER.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        yield obj
        i = end


def extract_json(text: str) -> Any | None:
    """The first JSON value in a reply (whole reply, fenced block, or embedded), else None."""
    t = _clean(text)
    if not t:
        return None
    for candidate in [t, *_FENCE.findall(t)]:
        try:
            return json.loads(candidate.strip())
        except ValueError:
            continue
    return next(iter_objects(t), None)


def _norm_choice(value: Any, allowed: Collection[str], default: str) -> str:
    v = str(value or "").strip().lower().replace("_", "-")
    if v in allowed:
        return v
    return {
        "critical": "high",
        "major": "high",
        "minor": "low",
        "warning": "medium",
        "performance-issue": "performance",
        "refactor": "improvement",
        "test": "test-gap",
        "tests": "test-gap",
        "missing-test": "test-gap",
        "vulnerability": "security",
        "error-handling": "robustness",
    }.get(v, default)


def _int(value: Any, default: int) -> int:
    try:
        return int(str(value).strip().split("-")[0])
    except (TypeError, ValueError):
        return default


def _candidates(text: str) -> list[dict[str, Any]]:
    """The finding objects in a reply: `{"findings": [...]}`, a bare list, or (truncated output) each complete object."""
    data = extract_json(text)
    if isinstance(data, dict) and isinstance(data.get("findings"), list):
        return [x for x in data["findings"] if isinstance(x, dict)]
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    t = _clean(text)
    out = [o for o in iter_objects(t) if isinstance(o, dict) and ("claim" in o or "title" in o or "issue" in o)]
    if out:
        return out
    for o in iter_objects(t):  # a findings array cut off before its closing bracket
        if isinstance(o, dict) and isinstance(o.get("findings"), list):
            return [x for x in o["findings"] if isinstance(x, dict)]
    return []


def parse_findings(text: str, chunk: Chunk, limit: int) -> list[dict[str, Any]]:
    """Normalised raw findings for one chunk (not yet checked against the file): bounded text, valid enums, line inside the chunk."""
    out = []
    for item in _candidates(text)[: max(1, limit)]:
        claim = str(
            item.get("claim") or item.get("title") or item.get("issue") or item.get("description") or ""
        ).strip()
        if not claim:
            continue
        line = _int(item.get("line") or item.get("lines"), chunk.start)
        out.append(
            {
                "path": chunk.path,
                "line": max(chunk.start, min(chunk.end, line)),
                "severity": _norm_choice(item.get("severity"), SEVERITIES, "medium"),
                "category": _norm_choice(item.get("category") or item.get("type"), CATEGORIES, "bug"),
                "claim": claim[:400],
                "quote": str(item.get("quote") or item.get("code") or "").strip()[:600],
                "why": str(item.get("why") or item.get("reason") or item.get("explanation") or "").strip()[:700],
                "suggestion": str(item.get("suggestion") or item.get("fix") or "").strip()[:700],
            }
        )
    return out


_VERDICT_LINE = re.compile(r"verdict\s*[:=]\s*[\"']?\s*(yes|no|unsure)\b", re.I)


def parse_verdict(text: str) -> dict[str, str]:
    """{"verdict": yes|no|unsure, "reason", "failing_input"} from JSON or a `VERDICT: YES` line; anything unclear is "unsure"."""
    t = _clean(text)
    data = extract_json(t)
    verdict = ""
    reason = failing = ""
    if isinstance(data, dict):
        verdict = str(data.get("verdict") or "").strip().lower()
        reason = str(data.get("reason") or data.get("why") or "").strip()
        failing = str(data.get("failing_input") or data.get("input") or "").strip()
    if verdict not in ("yes", "no", "unsure"):
        m = _VERDICT_LINE.search(t)
        verdict = m.group(1).lower() if m else "unsure"
    if not reason:
        m = re.search(r"reason\s*[:=]\s*(.+)", t, re.I)
        reason = (m.group(1) if m else t)[:600].strip()
    if not failing:
        m = re.search(r"failing[_ ]input\s*[:=]\s*(.+)", t, re.I)
        failing = m.group(1).strip() if m else ""
    return {"verdict": verdict, "reason": reason[:700], "failing_input": failing[:400]}
