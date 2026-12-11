#!/usr/bin/env python3
"""Checks the design_docs tree: links resolve, ids unique, every doc indexed, no empty files. Run from the repo root."""
import re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
docs = sorted(ROOT.rglob("*.md"))
problems = []
link = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
ids = {}
index = (ROOT / "INDEX.md").read_text()
# INDEX lists placeholders in grouped rows, so match on relative path
for f in docs:
    text = f.read_text()
    rel = f.relative_to(ROOT).as_posix()
    if not text.strip():
        problems.append(f"empty file: {rel}")
    for target in link.findall(text):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path = target.split("#")[0]
        if path and not (f.parent / path).resolve().exists():
            problems.append(f"broken link in {rel}: {target}")
    for m in re.finditer(r"\|\s*Document ID\s*\|\s*([A-Z]+-[A-Z]+-\d+)\s*\|", text):
        ids.setdefault(m.group(1), []).append(rel)
    if rel not in ("INDEX.md",) and rel not in index:
        problems.append(f"not in INDEX.md: {rel}")
for i, where in ids.items():
    if len(where) > 1:
        problems.append(f"duplicate id {i}: {where}")
# also check links in docs/ and the top-level guides that point into the docs
repo = ROOT.parent
for f in sorted((repo / "docs").rglob("*.md")) + [repo / n for n in ("README.md", "TODO.md", "CLAUDE.md")]:
    if not f.exists():
        continue
    for target in link.findall(f.read_text()):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path = target.split("#")[0]
        if path and not (f.parent / path).resolve().exists():
            problems.append(f"broken link in {f.relative_to(repo)}: {target}")

# coverage register: every listed item exists, every package/plugin has a row
cov = ROOT / "COVERAGE.md"
if cov.exists():
    ctext = cov.read_text()
    listed = set(re.findall(r"^\| `([^`]+)` \|", ctext, re.M))
    for item in listed:
        if not (repo / item).exists():
            problems.append(f"COVERAGE.md lists a missing path: {item}")
    expected = set()
    for base in ("src/pai", "device/src/pai_device", "plugin_registry/plugins", "frontend/lib"):
        for x in (repo / base).iterdir():
            if x.name.startswith(("__", ".")) or x.name in ("ReadMe.md", "version.py"):
                continue
            expected.add(f"{base}/{x.name}")
    for item in sorted(expected - listed):
        problems.append(f"COVERAGE.md has no row for: {item}")
print(f"{len(docs)} documents, {len(ids)} ids")
print("\n".join(problems) or "OK: no problems")
sys.exit(1 if problems else 0)
