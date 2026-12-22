#!/usr/bin/env python3
"""Ratchet for lint and type findings: existing ones are tolerated, new ones fail.

The code base predates ruff and mypy, so switching the rules on would fail every build. Instead a baseline
(``scripts/lint_baseline/<tool>.json``) records how many findings each file has per rule. A run fails when a
(file, rule) pair has MORE findings than the baseline allows; a file that is not in the baseline therefore has to be
clean. Fixing findings is never blocked, and ``--update`` locks the improvement in (it refuses to record a rise unless
``--allow-growth`` is given, so the baseline cannot be used to launder new violations).

Commands (run with the project's interpreter, ``.venv/bin/python``)::

    scripts/lint_ratchet.py ruff                  # lint everything against the baseline
    scripts/lint_ratchet.py ruff --files a.py b.py   # only these files (pre-commit hook)
    scripts/lint_ratchet.py mypy                  # strict typing of src/pai (about 2.5 minutes)
    scripts/lint_ratchet.py ruff --update         # lock in fewer findings
    scripts/lint_ratchet.py format-new --staged   # ruff format check for files ADDED in the index
    scripts/lint_ratchet.py format-new --base origin/main   # ... or added since a ref (CI)

Standard library only, so it also runs before the project's dependencies are installed (apart from ruff/mypy).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_DIR = Path(__file__).resolve().parent / "lint_baseline"

# Folders each tool looks at. mypy covers the backend package only: tests and the device package have no strict
# typing target yet (see docs/developer_guides/coding_standards.md, "Rollout").
RUFF_PATHS = (
    "src",
    "device/src",
    "packages/pai-trace/src",
    "packages/pai-prompts/src",
    "packages/pai-providers/src",
    "packages/pai-code-review/src",
    "packages/pai-bus/src",
    "packages/pai-causal/src",
    "tests",
    "device/tests",
    "packages/pai-trace/tests",
    "packages/pai-prompts/tests",
    "packages/pai-providers/tests",
    "packages/pai-code-review/tests",
    "packages/pai-bus/tests",
    "packages/pai-causal/tests",
    "scripts",
)
MYPY_PATHS = ("src/pai", "packages/pai-trace/src/pai_trace", "packages/pai-prompts/src/pai_prompts", "packages/pai-providers/src/pai_providers", "packages/pai-code-review/src/pai_code_review", "packages/pai-bus/src/pai_bus", "packages/pai-causal/src/pai_causal")
FORMAT_ROOTS = ("src/", "device/src/", "packages/", "tests/", "device/tests/", "scripts/")

# `path:line: error: message  [code]` (mypy with pretty = false).
_MYPY_LINE = re.compile(
    r"^(?P<file>[^:\s][^:]*):(?P<line>\d+)(?::\d+)?: error: (?P<msg>.*?)(?:\s+\[(?P<code>[\w-]+)\])?$"
)

EXIT_OK = 0
EXIT_VIOLATIONS = 1
EXIT_USAGE = 2


class Tool(StrEnum):
    """What the script can run; the value is also the baseline file name."""

    RUFF = "ruff"
    MYPY = "mypy"


@dataclass(frozen=True)
class Finding:
    """One reported problem, kept so a failure can show exactly what to fix."""

    path: str
    line: int
    code: str
    message: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: [{self.code}] {self.message}"


Baseline = dict[str, dict[str, int]]


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a tool from the repo root; its non-zero exit only means "findings", so it is not raised."""
    return subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True, check=False)


def collect_ruff(files: list[str] | None) -> list[Finding]:
    """Run ``ruff check`` (project settings in pyproject.toml) and parse its JSON report."""
    targets = files if files else list(RUFF_PATHS)
    result = _run([sys.executable, "-m", "ruff", "check", "--output-format=json", "--no-fix", *targets])
    if not result.stdout.strip():
        # No output at all means ruff itself failed (not installed, bad config): never read that as "clean".
        raise RuntimeError(f"ruff produced no report:\n{result.stderr.strip()}")
    findings: list[Finding] = []
    for item in json.loads(result.stdout):
        rel = _relative(item["filename"])
        findings.append(Finding(rel, item["location"]["row"], item["code"] or "syntax-error", item["message"]))
    return findings


def collect_mypy() -> list[Finding]:
    """Run mypy with the project settings and parse its one-line-per-error output."""
    result = _run([sys.executable, "-m", "mypy", "--no-error-summary", "--show-error-codes", *MYPY_PATHS])
    findings = [match for line in result.stdout.splitlines() if (match := _parse_mypy_line(line))]
    if result.returncode not in (0, 1) or (result.returncode == 1 and not findings):
        raise RuntimeError(f"mypy failed to run (exit {result.returncode}):\n{result.stdout}{result.stderr}")
    return findings


def _parse_mypy_line(line: str) -> Finding | None:
    match = _MYPY_LINE.match(line)
    if match is None:
        return None
    return Finding(match["file"], int(match["line"]), match["code"] or "unknown", match["msg"])


def _relative(filename: str) -> str:
    path = Path(filename)
    return path.relative_to(REPO_ROOT).as_posix() if path.is_absolute() else path.as_posix()


def count(findings: list[Finding]) -> Baseline:
    """Findings per file per rule, keys sorted so the baseline file diffs cleanly."""
    counter: Counter[tuple[str, str]] = Counter((f.path, f.code) for f in findings)
    result: Baseline = {}
    for (path, code), number in sorted(counter.items()):
        result.setdefault(path, {})[code] = number
    return result


def load_baseline(tool: Tool) -> Baseline:
    path = BASELINE_DIR / f"{tool}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_baseline(tool: Tool, baseline: Baseline) -> None:
    BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    text = json.dumps(baseline, indent=1, sort_keys=True) + "\n"
    (BASELINE_DIR / f"{tool}.json").write_text(text, encoding="utf-8")


@dataclass(frozen=True)
class Comparison:
    """Result of holding current counts against the baseline."""

    regressions: dict[tuple[str, str], tuple[int, int]]  # (file, rule) -> (allowed, now)
    improvements: dict[tuple[str, str], tuple[int, int]]


def compare(current: Baseline, baseline: Baseline, only_files: set[str] | None = None) -> Comparison:
    """Pairs above their allowance are regressions; pairs below it are improvements to lock in."""
    regressions: dict[tuple[str, str], tuple[int, int]] = {}
    improvements: dict[tuple[str, str], tuple[int, int]] = {}
    for path in set(current) | set(baseline):
        if only_files is not None and path not in only_files:
            continue
        for code in set(current.get(path, {})) | set(baseline.get(path, {})):
            allowed = baseline.get(path, {}).get(code, 0)
            now = current.get(path, {}).get(code, 0)
            if now > allowed:
                regressions[(path, code)] = (allowed, now)
            elif now < allowed:
                improvements[(path, code)] = (allowed, now)
    return Comparison(regressions, improvements)


def merge_update(current: Baseline, baseline: Baseline, *, allow_growth: bool, only_files: set[str] | None) -> Baseline:
    """The baseline after ``--update``: current counts, for the files that were checked."""
    comparison = compare(current, baseline, only_files)
    if comparison.regressions and not allow_growth:
        raise ValueError("refusing to record more findings than the baseline allows (use --allow-growth to override)")
    if only_files is None:
        return current
    merged = {path: codes for path, codes in baseline.items() if path not in only_files}
    merged.update({path: codes for path, codes in current.items() if path in only_files})
    return merged


def run_ratchet(tool: Tool, files: list[str] | None, update: bool, allow_growth: bool) -> int:
    findings = collect_ruff(files) if tool is Tool.RUFF else collect_mypy()
    only_files = {_relative(str((REPO_ROOT / f).resolve())) for f in files} if files else None
    current = count(findings)
    baseline = load_baseline(tool)

    if update:
        try:
            save_baseline(tool, merge_update(current, baseline, allow_growth=allow_growth, only_files=only_files))
        except ValueError as error:
            print(f"{tool}: {error}", file=sys.stderr)
            return EXIT_VIOLATIONS
        print(f"{tool}: baseline updated ({sum(sum(c.values()) for c in current.values())} findings tolerated).")
        return EXIT_OK

    comparison = compare(current, baseline, only_files)
    if comparison.regressions:
        _report_regressions(tool, findings, comparison)
        return EXIT_VIOLATIONS
    note = ""
    if comparison.improvements:
        note = (
            f" {len(comparison.improvements)} rule/file pairs improved: run `scripts/lint_ratchet.py {tool} --update`."
        )
    print(f"{tool}: no new findings.{note}")
    return EXIT_OK


def _report_regressions(tool: Tool, findings: list[Finding], comparison: Comparison) -> None:
    print(f"{tool}: new findings (baseline allows fewer). Fix them; do not add suppressions to hide them.\n")
    for (path, code), (allowed, now) in sorted(comparison.regressions.items()):
        print(f"{path}  {code}: {now} found, {allowed} allowed")
        for finding in findings:
            if finding.path == path and finding.code == code:
                print(f"    {finding.render()}")


def added_python_files(base: str | None, staged: bool) -> list[str]:
    """Python files ADDED (never merely modified) in the index or since ``base``."""
    command = ["git", "diff", "--name-only", "--diff-filter=A"]
    command += ["--cached"] if staged else [f"{base}...HEAD"]
    result = _run(command)
    if result.returncode != 0:
        raise RuntimeError(f"git diff failed: {result.stderr.strip()}")
    return [f for f in result.stdout.splitlines() if f.endswith(".py") and f.startswith(FORMAT_ROOTS)]


def run_format_new(base: str | None, staged: bool) -> int:
    """New files must already be in ``ruff format`` style; legacy files are left alone on purpose."""
    files = added_python_files(base, staged)
    if not files:
        print("format-new: no new Python files.")
        return EXIT_OK
    result = _run([sys.executable, "-m", "ruff", "format", "--check", "--diff", *files])
    if result.returncode != 0:
        print(result.stdout + result.stderr)
        print("format-new: run `.venv/bin/python -m ruff format <file>` on the new files above.")
        return EXIT_VIOLATIONS
    print(f"format-new: {len(files)} new file(s) formatted.")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for tool in Tool:
        p = sub.add_parser(tool.value, help=f"check {tool.value} findings against the baseline")
        p.add_argument("--files", nargs="+", help="only these files (default: everything)")
        p.add_argument("--update", action="store_true", help="rewrite the baseline from the current findings")
        p.add_argument("--allow-growth", action="store_true", help="with --update: accept MORE findings (reviewed)")
    fmt = sub.add_parser("format-new", help="ruff format check for files added in the index or since a ref")
    group = fmt.add_mutually_exclusive_group(required=True)
    group.add_argument("--staged", action="store_true", help="files added in the git index")
    group.add_argument("--base", help="files added since this ref (three-dot diff), e.g. origin/main")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "format-new":
            return run_format_new(args.base, args.staged)
        return run_ratchet(Tool(args.command), args.files, args.update, args.allow_growth)
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
