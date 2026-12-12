#!/usr/bin/env python3
"""Run the whole test suite as one pytest process per test directory, several at a time.

    .venv/bin/python scripts/run_tests_parallel.py              # everything: tests/* and device/tests
    .venv/bin/python scripts/run_tests_parallel.py -j 12        # more processes
    .venv/bin/python scripts/run_tests_parallel.py tests/planning tests/tasks   # only these directories
    .venv/bin/python scripts/run_tests_parallel.py --skip-leaks # leave tests/leaks out
    .venv/bin/python scripts/run_tests_parallel.py --xdist 4    # ALSO split each directory over 4 xdist workers

Splitting by directory needs nothing but pytest. pytest-xdist (a dev dependency) is optional on top: `--xdist N`
adds `-n N` to every directory except tests/leaks, which must never run under xdist. Do not combine a big `-j` with
a big `--xdist` on a small machine: that is jobs x workers processes.

What it does for you:
  * the slowest-looking directories start first (most test files), so the run does not end on one long straggler;
  * tests/leaks runs LAST and ALONE: those tests measure memory growth, and a busy machine makes them flaky;
  * a throwaway SECURITY__JWT_SECRET / SECURITY__ENCRYPTION_KEY is set for the children when your environment has
    none. A few directories (tests/security, tests/task_events) only pass in a full single-process run otherwise,
    because another test file happens to set the secret first. Nothing is written to disk; a real value in your
    environment or .env is never replaced;
  * every directory's full output goes to its own log (default: a temp folder, printed at the end); a failing
    directory shows its FAILED/ERROR lines right away;
  * exit status is 0 only when every directory passed (a directory with nothing to run, pytest exit 5, is fine).

Directories share nothing on purpose, but if a failure only shows up here, rerun that directory alone
(`.venv/bin/python -m pytest <dir> -q`) before believing it. Standard library only.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence

REPO = Path(__file__).resolve().parent.parent
LEAKS = "tests/leaks"
OK_EXIT_CODES = (0, 5)          # 5 = pytest collected nothing (everything deselected): not a failure

_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?)")
_FAIL_LINE = re.compile(r"^(FAILED|ERROR) ")


@dataclass
class DirResult:
    path: str
    exit_code: int
    seconds: float
    log: Path
    counts: Dict[str, int] = field(default_factory=dict)
    failures: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code in OK_EXIT_CODES


def parse_summary(output: str) -> Dict[str, int]:
    """Counts from pytest's last summary line ('3 failed, 77 passed, 5 skipped in 2.9s'); {} when there is none."""
    for line in reversed(output.splitlines()):
        found = _COUNT.findall(line)
        if found and " in " in line:
            counts: Dict[str, int] = {}
            for n, word in found:
                key = "errors" if word.startswith("error") else "warnings" if word.startswith("warning") else word
                counts[key] = counts.get(key, 0) + int(n)
            return counts
    return {}


def failing_lines(output: str, limit: int = 12) -> List[str]:
    """The 'FAILED path::test - reason' / 'ERROR ...' lines of pytest's short summary, capped."""
    lines = [line.strip() for line in output.splitlines() if _FAIL_LINE.match(line)]
    return lines[:limit] + ([f"... and {len(lines) - limit} more"] if len(lines) > limit else [])


def discover(repo: Path = REPO) -> List[str]:
    """Every test directory (one process each), most test files first. tests/leaks is not in the list: it runs last."""
    dirs = []
    for d in sorted((repo / "tests").iterdir()):
        if d.is_dir() and d.name != "__pycache__" and f"tests/{d.name}" != LEAKS and any(d.rglob("test_*.py")):
            dirs.append(f"tests/{d.name}")
    if (repo / "device" / "tests").is_dir():
        dirs.append("device/tests")
    return sorted(dirs, key=lambda p: -sum(1 for _ in (repo / p).rglob("test_*.py")))


def child_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment for the pytest children: a throwaway auth secret only if there is none."""
    env = dict(os.environ if base is None else base)
    for name in ("SECURITY__JWT_SECRET", "SECURITY__ENCRYPTION_KEY"):
        if not env.get(name):
            env[name] = secrets.token_hex(32)
    return env


def run_one(path: str, log_dir: Path, env: Dict[str, str], extra: Sequence[str] = ()) -> DirResult:
    log = log_dir / (path.replace("/", "_") + ".log")
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", path, "-q", "-p", "no:cacheprovider", *extra],
        cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    log.write_text(proc.stdout)
    return DirResult(path, proc.returncode, time.monotonic() - t0, log,
                     parse_summary(proc.stdout), failing_lines(proc.stdout))


def describe(r: DirResult) -> str:
    c = r.counts
    bits = [f"{c[k]} {k}" for k in ("passed", "failed", "errors", "skipped") if c.get(k)]
    return f"{'ok  ' if r.ok else 'FAIL'} {r.path:<28} {', '.join(bits) or 'nothing ran':<34} {r.seconds:6.1f}s"


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="test directories to run (default: all of them)")
    ap.add_argument("-j", "--jobs", type=int, default=min(8, max(2, (os.cpu_count() or 4) // 2)),
                    help="pytest processes at once (default: half the cores, at most 8)")
    ap.add_argument("--skip-leaks", action="store_true", help="do not run tests/leaks at the end")
    ap.add_argument("--xdist", type=int, default=0, metavar="N",
                    help="also run each directory (not tests/leaks) on N pytest-xdist workers (default: off)")
    ap.add_argument("--log-dir", type=Path, help="where each directory's log goes (default: a temp folder)")
    ap.add_argument("--pytest-arg", action="append", default=[], metavar="ARG",
                    help="extra argument for every pytest process (repeatable), e.g. --pytest-arg=-x")
    args = ap.parse_args(argv)

    explicit = [p.rstrip("/") for p in args.paths]
    todo = [p for p in explicit if p != LEAKS] if explicit else discover()
    leaks = (LEAKS in explicit) if explicit else not args.skip_leaks
    if args.skip_leaks:
        leaks = False
    log_dir = args.log_dir or Path(tempfile.mkdtemp(prefix="pai-tests-"))
    log_dir.mkdir(parents=True, exist_ok=True)
    env = child_env()
    split = ["-n", str(args.xdist)] if args.xdist > 0 else []

    print(f"{len(todo)} test directories, {args.jobs} at a time"
          f"{', then tests/leaks alone' if leaks else ''}; logs in {log_dir}", flush=True)
    started = time.monotonic()
    results: List[DirResult] = []
    with cf.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for r in cf.as_completed([pool.submit(run_one, p, log_dir, env, [*split, *args.pytest_arg]) for p in todo]):
            res = r.result()
            results.append(res)
            print(describe(res), flush=True)
            for line in ([] if res.ok else res.failures):
                print(f"       {line}", flush=True)
    if leaks:
        res = run_one(LEAKS, log_dir, env, args.pytest_arg)       # nothing else is running now
        results.append(res)
        print(describe(res), flush=True)
        for line in ([] if res.ok else res.failures):
            print(f"       {line}", flush=True)

    totals: Dict[str, int] = {}
    for r in results:
        for k, v in r.counts.items():
            totals[k] = totals.get(k, 0) + v
    bad = [r for r in results if not r.ok]
    print(f"\n{totals.get('passed', 0)} passed, {totals.get('failed', 0)} failed, "
          f"{totals.get('errors', 0)} errors, {totals.get('skipped', 0)} skipped "
          f"in {time.monotonic() - started:.0f}s ({len(results)} directories)")
    for r in bad:
        print(f"  FAILED DIRECTORY {r.path} (exit {r.exit_code}): see {r.log}; "
              f"rerun alone with: {Path(sys.executable).name} -m pytest {r.path} -q")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
