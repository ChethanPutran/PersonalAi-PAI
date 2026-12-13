"""Turning findings into something a person reads in the morning. All text here came from a model: it is bounded and shown as text."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from .models import Finding, ReviewConfig, severity_rank

_TYPE = {
    "bug": "bug",
    "security": "bug",
    "robustness": "gap",
    "performance": "debt",
    "improvement": "debt",
    "test-gap": "gap",
}
_SEV = {"high": "High", "medium": "Medium", "low": "Low"}


def _one_line(s: str, n: int = 300) -> str:
    return " ".join(str(s).split())[:n].replace("|", "\\|")


def _sorted(fs: Iterable[Finding]) -> list[Finding]:
    return sorted(fs, key=lambda f: (severity_rank(f.severity), f.path, f.line))


AREA_DEPTH = 3  # path components that name an area


def _area(path: str) -> str:
    parts = path.split("/")
    return "/".join(parts[:AREA_DEPTH]) if len(parts) > AREA_DEPTH else "/".join(parts[:-1]) or "."


def render_markdown(config: ReviewConfig, findings: list[Finding], progress: dict[str, Any]) -> str:
    confirmed = [f for f in findings if f.verdict == "yes"]
    unsure = [f for f in findings if f.verdict in ("unsure", "pending", "skipped")]
    rejected = [f for f in findings if f.verdict == "no"]
    out = [
        f"# Code review: {config.root}",
        "",
        f"Generated {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}. The model's verdicts are leads for a person to check, not proof.",
        "",
        f"- Files {progress.get('files_total', 0)}, chunks reviewed {progress.get('chunks_done', 0)} of {progress.get('chunks_total', 0)} "
        f"(failed {progress.get('chunks_failed', 0)}, resumed-skipped {progress.get('chunks_skipped', 0)})",
        f"- Findings: {len(confirmed)} confirmed, {len(unsure)} unsure/unchecked, {len(rejected)} rejected by the check, "
        f"{progress.get('dropped_unquoted', 0)} dropped (quoted code not in the file)",
        f"- State: {progress.get('state', '?')}" + (f" ({progress['error']})" if progress.get("error") else ""),
        "",
    ]

    def section(title: str, fs: list[Finding], show_reason: bool) -> None:
        if not fs:
            return
        out.extend([f"## {title}", ""])
        groups: dict[str, list[Finding]] = defaultdict(list)
        for f in _sorted(fs):
            groups[_area(f.path)].append(f)
        for area in sorted(groups):
            out.extend([f"### {area}", ""])
            for f in groups[area]:
                out.append(
                    f"- **{_SEV.get(f.severity, f.severity)} · {f.category}** `{f.path}:{f.line}` — {_one_line(f.claim, 400)}"
                )
                if f.why:
                    out.append(f"  - Why: {_one_line(f.why, 500)}")
                if f.quote:
                    code = _one_line(f.quote, 200).replace(chr(96), chr(39))
                    out.append(f"  - Code: `{code}`")
                if f.suggestion:
                    out.append(f"  - Fix: {_one_line(f.suggestion, 400)}")
                if show_reason and f.verdict_reason:
                    out.append(f"  - Check: {_one_line(f.verdict_reason, 500)}")
                if f.failing_input:
                    out.append(f"  - Failing input: {_one_line(f.failing_input, 300)}")
            out.append("")

    section("Confirmed by the second check", confirmed, True)
    section("Unsure or not checked", unsure, True)
    return "\n".join(out).rstrip() + "\n"


def render_json(config: ReviewConfig, findings: list[Finding], progress: dict[str, Any]) -> str:
    return json.dumps(
        {"config": config.to_json(), "progress": progress, "findings": [f.to_json() for f in _sorted(findings)]},
        indent=1,
        ensure_ascii=False,
        default=str,
    )


def render_issue_rows(findings: list[Finding], *, first_id: str = "ISS-NNNN", module: str = "[module](path.md)") -> str:
    """`ISSUES.md`-style rows for the confirmed findings (a person fills in the id and the owning doc)."""
    rows = []
    for f in _sorted(x for x in findings if x.verdict == "yes"):
        rows.append(
            f"| {first_id} | {_TYPE.get(f.category, 'gap')} | {_SEV.get(f.severity, 'Low')} | {module} | {_one_line(f.claim, 400)} "
            f"(`{f.path}:{f.line}`) | {_one_line(f.why, 300)} | {_one_line(f.suggestion, 300) or 'n/a'} | Open |"
        )
    return "\n".join(rows) + ("\n" if rows else "")
