#!/usr/bin/env python3
"""Run the test suites of the side(s) you changed: backend (pytest, one process per directory) and/or frontend (flutter test).

    .venv/bin/python scripts/run_tests_parallel.py              # auto: the sides your diff against origin/main touches
    .venv/bin/python scripts/run_tests_parallel.py --all        # both sides, whatever changed
    .venv/bin/python scripts/run_tests_parallel.py --only frontend    # or --only backend
    .venv/bin/python scripts/run_tests_parallel.py --list       # say what would run and why, run nothing
    .venv/bin/python scripts/run_tests_parallel.py -j 12        # more processes
    .venv/bin/python scripts/run_tests_parallel.py tests/planning tests/tasks   # only these directories
    .venv/bin/python scripts/run_tests_parallel.py --skip-leaks # leave tests/leaks out
    .venv/bin/python scripts/run_tests_parallel.py --xdist 4    # ALSO split each directory over 4 xdist workers

Which side runs (the same path rules as the `changes` job in .github/workflows/tests.yml): `frontend/*` -> frontend;
`src/ tests/ device/ packages/ prompts/ config/ scripts/ pyproject.toml uv.lock pytest.ini` -> backend; `*.md` -> nothing;
the workflow file -> both. The diff is your branch plus uncommitted and untracked files against the merge-base with
origin/main. When git cannot tell, BOTH run. A backend change can break the app without any Dart file changing (API
shapes): use --all before merging those. Within a side the whole suite runs; directories you touched run first.
Frontend: ONE `flutter test` process (it already runs files in parallel; -j via --frontend-jobs), goldens skipped as in
CI (--goldens compares them), started with the pytest directories and finished before tests/leaks. pubspec.lock is put
back if flutter rewrote it. Explicit paths: `frontend/...` go to flutter, everything else to pytest.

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
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LEAKS = "tests/leaks"
OK_EXIT_CODES = (0, 5)  # 5 = pytest collected nothing (everything deselected): not a failure

_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped|deselected|xfailed|xpassed|warnings?)")
_FAIL_LINE = re.compile(r"^(FAILED|ERROR) ")


@dataclass
class DirResult:
    path: str
    exit_code: int
    seconds: float
    log: Path
    counts: dict[str, int] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code in OK_EXIT_CODES


def parse_summary(output: str) -> dict[str, int]:
    """Counts from pytest's last summary line ('3 failed, 77 passed, 5 skipped in 2.9s'); {} when there is none."""
    for line in reversed(output.splitlines()):
        found = _COUNT.findall(line)
        if found and " in " in line:
            counts: dict[str, int] = {}
            for n, word in found:
                key = "errors" if word.startswith("error") else "warnings" if word.startswith("warning") else word
                counts[key] = counts.get(key, 0) + int(n)
            return counts
    return {}


def failing_lines(output: str, limit: int = 12) -> list[str]:
    """The 'FAILED path::test - reason' / 'ERROR ...' lines of pytest's short summary, capped."""
    lines = [line.strip() for line in output.splitlines() if _FAIL_LINE.match(line)]
    return lines[:limit] + ([f"... and {len(lines) - limit} more"] if len(lines) > limit else [])


def discover(repo: Path = REPO) -> list[str]:
    """Every test directory (one process each), most test files first. tests/leaks is not in the list: it runs last."""
    dirs = []
    for d in sorted((repo / "tests").iterdir()):
        if d.is_dir() and d.name != "__pycache__" and f"tests/{d.name}" != LEAKS and any(d.rglob("test_*.py")):
            dirs.append(f"tests/{d.name}")
    for extra in EXTRA_TEST_DIRS:
        if (repo / extra).is_dir():
            dirs.append(extra)
    return sorted(dirs, key=lambda p: -sum(1 for _ in (repo / p).rglob("test_*.py")))


def child_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for the pytest children: a throwaway auth secret only if there is none."""
    env = dict(os.environ if base is None else base)
    for name in ("SECURITY__JWT_SECRET", "SECURITY__ENCRYPTION_KEY"):
        if not env.get(name):
            env[name] = secrets.token_hex(32)
    return env


def run_one(path: str, log_dir: Path, env: dict[str, str], extra: Sequence[str] = ()) -> DirResult:
    log = log_dir / (path.replace("/", "_") + ".log")
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", path, "-q", "-p", "no:cacheprovider", *extra],
        cwd=REPO,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    log.write_text(proc.stdout)
    return DirResult(
        path, proc.returncode, time.monotonic() - t0, log, parse_summary(proc.stdout), failing_lines(proc.stdout)
    )


def describe(r: DirResult) -> str:
    c = r.counts
    bits = [f"{c[k]} {k}" for k in ("passed", "failed", "errors", "skipped") if c.get(k)]
    return f"{'ok  ' if r.ok else 'FAIL'} {r.path:<28} {', '.join(bits) or 'nothing ran':<34} {r.seconds:6.1f}s"


FRONTEND = "frontend"
BACKEND_PREFIXES = ("src/", "tests/", "device/", "packages/", "prompts/", "skills/", "connectors/", "config/", "scripts/")
# A changed manifest or artifact also needs tests/plugins/test_registry_*.py (the backend side of the registry checks).
BACKEND_FILES = ("pyproject.toml", "uv.lock", "pytest.ini")
WORKFLOW = ".github/workflows/tests.yml"
# `plugin_registry/tests` (the registry's own tests) is run by plugin-manifests.yml, not tests.yml: what it reads
# is what that workflow's `paths:` filter lists, and a test keeps the two in step.
EXTRA_TEST_DIRS = ("device/tests", "packages/pai-trace/tests", "packages/pai-prompts/tests", "packages/pai-providers/tests", "packages/pai-code-review/tests", "packages/pai-bus/tests", "packages/pai-causal/tests", "plugin_registry/tests")
REGISTRY_WORKFLOW = ".github/workflows/plugin-manifests.yml"
REGISTRY_PREFIXES = ("plugin_registry/", "src/pai/plugins/", "device/src/pai_device/plugins/")
REGISTRY_FILES = ("scripts/bump_plugin.py", "src/pai/version.py", "pyproject.toml")
_FLUTTER_COUNT = re.compile(r"\+(\d+)(?: ~(\d+))?(?: -(\d+))?: ")


def sides_for(files: Sequence[str]) -> dict[str, bool]:
    """Which suites a set of changed files needs: the rules of the `changes` job in tests.yml."""
    backend = frontend = False
    for f in files:
        if f == WORKFLOW:
            backend = frontend = True
        elif f == REGISTRY_WORKFLOW:
            backend = True
        elif f.endswith(".md"):
            continue
        elif f.startswith("frontend/"):
            frontend = True
        elif f == "scripts/check_commit_msg.py":
            continue
        elif f.startswith(BACKEND_PREFIXES + REGISTRY_PREFIXES) or f in BACKEND_FILES + REGISTRY_FILES:
            backend = True
    return {"backend": backend, "frontend": frontend}


def _git(args: Sequence[str], repo: Path) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def changed_files(repo: Path = REPO, base: str = "origin/main") -> list[str] | None:
    """Files changed since the merge-base with `base` (committed, uncommitted, untracked); None when git cannot say."""
    mb = _git(["merge-base", "HEAD", base], repo)
    if mb is None or not mb.strip():
        return None
    tracked = _git(["diff", "--name-only", mb.strip()], repo)
    untracked = _git(["ls-files", "--others", "--exclude-standard"], repo)
    if tracked is None or untracked is None:
        return None
    return sorted({f for f in (tracked + untracked).splitlines() if f})


def plan_run(only: str | None, run_all: bool, files: Sequence[str] | None) -> tuple:
    """(sides, reason). --all / --only win; otherwise the diff decides; no diff information = both (like CI)."""
    if run_all:
        return {"backend": True, "frontend": True}, "--all"
    if only:
        return {"backend": only == "backend", "frontend": only == "frontend"}, f"--only {only}"
    if files is None:
        return {"backend": True, "frontend": True}, "cannot read the git diff: running both"
    sides = sides_for(files)
    if not any(sides.values()):
        return sides, f"{len(files)} changed file(s), none needs tests (docs only?)"
    return sides, f"{len(files)} changed file(s) -> " + " + ".join(k for k, v in sides.items() if v)


def touched_first(dirs: Sequence[str], files: Sequence[str] | None) -> list[str]:
    """Same directories, the ones whose tests or source folder (src/pai/<area>) changed first. Never drops one."""
    if not files:
        return list(dirs)

    def hit(d: str) -> bool:
        area = d.split("/")[-1] if d.startswith("tests/") else None
        return any(f.startswith(d + "/") or (area and f.startswith(f"src/pai/{area}/")) for f in files)

    return [d for d in dirs if hit(d)] + [d for d in dirs if not hit(d)]


def parse_flutter(output: str) -> dict[str, int]:
    """Counts from the last progress line of `flutter test -r expanded` ('01:09 +1163 ~2 -4: ...')."""
    for line in reversed(output.splitlines()):
        m = _FLUTTER_COUNT.search(line)
        if m:
            counts = {"passed": int(m.group(1))}
            if m.group(2):
                counts["skipped"] = int(m.group(2))
            if m.group(3):
                counts["failed"] = int(m.group(3))
            return counts
    return {}


def flutter_failures(output: str, limit: int = 12) -> list[str]:
    """The test names under flutter's 'Failing tests:' block, capped."""
    lines: list[str] = []
    take = False
    for line in output.splitlines():
        if line.startswith("Failing tests:"):
            take = True
        elif take and line.strip():
            lines.append(line.strip())
        elif take:
            break
    return lines[:limit] + ([f"... and {len(lines) - limit} more"] if len(lines) > limit else [])


def find_flutter(explicit: str | None = None) -> str | None:
    return explicit or os.environ.get("FLUTTER_BIN") or shutil.which("flutter")


def run_frontend(
    log_dir: Path,
    env: dict[str, str],
    flutter: str,
    jobs: int = 0,
    goldens: bool = False,
    extra: Sequence[str] = (),
    paths: Sequence[str] = (),
    repo: Path = REPO,
) -> DirResult:
    """One `flutter test` process in frontend/. Goldens are skipped like in CI unless asked; pubspec.lock is restored."""
    log = log_dir / "frontend.log"
    lock = repo / "frontend" / "pubspec.lock"
    before = lock.read_bytes() if lock.is_file() else None
    env = dict(env)
    if not goldens:
        env["PAI_SKIP_GOLDENS"] = "1"
    cmd = [flutter, "test", "-r", "expanded", *(["-j", str(jobs)] if jobs > 0 else []), *extra, *paths]
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=repo / "frontend",
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
        out, code = proc.stdout, proc.returncode
    except OSError as exc:
        out, code = f"could not start {flutter}: {exc}\n", 127
    finally:
        if before is not None and lock.is_file() and lock.read_bytes() != before:
            lock.write_bytes(before)  # `flutter test` runs `pub get`; do not leave the repo dirty
    log.write_text(out)
    return DirResult(FRONTEND, code, time.monotonic() - t0, log, parse_flutter(out), flutter_failures(out))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "paths",
        nargs="*",
        help="test directories to run (frontend/... goes to flutter); default: the sides your diff touches",
    )
    side = ap.add_mutually_exclusive_group()
    side.add_argument("--all", action="store_true", help="run both sides, whatever changed")
    side.add_argument("--only", choices=("backend", "frontend"), help="run just this side")
    ap.add_argument("--base", default="origin/main", help="ref the diff is taken against (default: origin/main)")
    ap.add_argument("--list", action="store_true", help="print what would run and why, then exit")
    ap.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=min(8, max(2, (os.cpu_count() or 4) // 2)),
        help="pytest processes at once (default: half the cores, at most 8)",
    )
    ap.add_argument("--skip-leaks", action="store_true", help="do not run tests/leaks at the end")
    ap.add_argument(
        "--xdist",
        type=int,
        default=0,
        metavar="N",
        help="also run each directory (not tests/leaks) on N pytest-xdist workers (default: off)",
    )
    ap.add_argument(
        "--frontend-jobs", type=int, default=0, metavar="N", help="flutter test --concurrency (default: flutter's own)"
    )
    ap.add_argument("--goldens", action="store_true", help="compare golden images (CI skips them: SDK/font drift)")
    ap.add_argument("--flutter", help="path of the flutter binary (default: $FLUTTER_BIN, then PATH)")
    ap.add_argument("--log-dir", type=Path, help="where each directory's log goes (default: a temp folder)")
    ap.add_argument(
        "--pytest-arg",
        action="append",
        default=[],
        metavar="ARG",
        help="extra argument for every pytest process (repeatable), e.g. --pytest-arg=-x",
    )
    args = ap.parse_args(argv)

    explicit = [p.rstrip("/") for p in args.paths]
    explicit_front = [p for p in explicit if p == FRONTEND or p.startswith("frontend/")]
    explicit_back = [p for p in explicit if p not in explicit_front]
    files: list[str] | None = None
    if explicit:
        sides = {"backend": bool(explicit_back), "frontend": bool(explicit_front)}
        reason = "paths given"
    else:
        files = changed_files(base=args.base)
        sides, reason = plan_run(args.only, args.all, files)
    flutter = find_flutter(args.flutter) if sides["frontend"] else None

    todo = ([p for p in explicit_back if p != LEAKS] if explicit else discover()) if sides["backend"] else []
    todo = touched_first(todo, files)
    leaks = sides["backend"] and ((LEAKS in explicit_back) if explicit else not args.skip_leaks)
    if args.skip_leaks:
        leaks = False
    print(
        f"plan: {reason}\n  backend:  {'run' if sides['backend'] else 'skip'}"
        f"\n  frontend: {'run' if sides['frontend'] else 'skip'}",
        flush=True,
    )
    if args.list:
        print(f"  directories: {', '.join(todo + ([LEAKS] if leaks else [])) or '-'}")
        return 0
    if sides["frontend"] and not flutter:
        print(
            "frontend tests are needed but no flutter binary was found "
            "(put it on PATH, set FLUTTER_BIN, pass --flutter, or run --only backend)",
            file=sys.stderr,
        )
        return 1
    if not sides["backend"] and not sides["frontend"]:
        print("nothing to run")
        return 0

    log_dir = args.log_dir or Path(tempfile.mkdtemp(prefix="pai-tests-"))
    log_dir.mkdir(parents=True, exist_ok=True)
    env = child_env()
    split = ["-n", str(args.xdist)] if args.xdist > 0 else []

    print(
        f"{len(todo)} test directories, {args.jobs} at a time"
        f"{', then tests/leaks alone' if leaks else ''}"
        f"{', plus flutter test' if sides['frontend'] else ''}; logs in {log_dir}",
        flush=True,
    )
    started = time.monotonic()
    results: list[DirResult] = []

    def show(res: DirResult) -> None:
        results.append(res)
        print(describe(res), flush=True)
        for line in [] if res.ok else res.failures:
            print(f"       {line}", flush=True)

    with cf.ThreadPoolExecutor(max_workers=max(1, args.jobs) + 1) as pool:
        front = (
            pool.submit(
                run_frontend,
                log_dir,
                env,
                flutter,
                args.frontend_jobs,
                args.goldens,
                (),
                explicit_front_paths(explicit_front),
            )
            if sides["frontend"]
            else None
        )
        pending = [pool.submit(run_one, p, log_dir, env, [*split, *args.pytest_arg]) for p in todo]
        for r in cf.as_completed(pending):
            show(r.result())
        if front is not None:
            show(front.result())  # flutter is done before tests/leaks measures memory
    if leaks:
        show(run_one(LEAKS, log_dir, env, args.pytest_arg))  # nothing else is running now

    totals: dict[str, int] = {}
    for r in results:
        for k, v in r.counts.items():
            totals[k] = totals.get(k, 0) + v
    bad = [r for r in results if not r.ok]
    print(
        f"\n{totals.get('passed', 0)} passed, {totals.get('failed', 0)} failed, "
        f"{totals.get('errors', 0)} errors, {totals.get('skipped', 0)} skipped "
        f"in {time.monotonic() - started:.0f}s ({len(results)} directories)"
    )
    for r in bad:
        rerun = (
            "cd frontend && flutter test"
            if r.path == FRONTEND
            else f"{Path(sys.executable).name} -m pytest {r.path} -q"
        )
        print(f"  FAILED DIRECTORY {r.path} (exit {r.exit_code}): see {r.log}; rerun alone with: {rerun}")
    return 1 if bad else 0


def explicit_front_paths(paths: Sequence[str]) -> list[str]:
    """`frontend/test/ui` -> `test/ui` (flutter runs inside frontend/); a bare `frontend` means everything."""
    return [p[len("frontend/") :] for p in paths if p.startswith("frontend/")]


if __name__ == "__main__":
    raise SystemExit(main())
