"""One check of one watch. Pure and bounded: no network, no LLM, only /proc and one file's tail."""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple
try:                                                       # Python 3.11+
    import re._parser as _sre_parse
    import re._constants as _sre_constants
except ImportError:                                        # pragma: no cover
    import sre_parse as _sre_parse
    import sre_constants as _sre_constants

MAX_PATTERNS, MAX_PATTERN_LEN = 10, 200
MIN_INTERVAL, MAX_INTERVAL = 5, 3600
READ_BYTES = 64 * 1024            # at most this much of the log per check
MAX_LINES = 5000
MAX_LINE = 2000
NOT_FOUND_LIMIT = 3               # checks a process may be missing before "not found" becomes an error
LOG_MISSING_LIMIT = 5

_SPLIT = re.compile(r"[\r\n]+")                      # progress bars (tqdm) redraw one line with \r


def regex_danger(pattern: str) -> Optional[str]:
    """Why a pattern may take exponential time on a backtracking engine, or None. Walks the PARSED pattern (so
    ``(a|aa)+$``, ``(a|a)*b`` and ``(a|a?)+$`` are seen, which a text match cannot do): a repeat that can run many
    times may not contain another repeat, an alternation, or a conditional group. Python's ``re`` cannot be
    interrupted (it holds the GIL), so patterns are refused up front; mirrors pai.watch.models (this package imports nothing from `pai`)."""
    try:
        parsed = _sre_parse.parse(pattern)
    except Exception:
        return None                                        # not a valid expression: the caller reports that
    big = lambda hi: hi == _sre_constants.MAXREPEAT or hi > 20       # noqa: E731

    def walk(items, inside_big: bool) -> Optional[str]:
        for op, av in items:
            name = str(op)
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                lo, hi, body = av
                if inside_big and hi > 1:
                    return "a repeat inside a repeat"
                found = walk(body, inside_big or (big(hi) and hi > 1))
                if found:
                    return found
            elif name == "BRANCH":
                if inside_big:
                    return "an alternation inside a repeat"
                for alt in av[1]:
                    found = walk(alt, inside_big)
                    if found:
                        return found
            elif name == "GROUPREF_EXISTS":
                if inside_big:
                    return "a conditional inside a repeat"
                for alt in (av[1], av[2]):
                    found = walk(alt or [], inside_big)
                    if found:
                        return found
            elif name == "SUBPATTERN":
                found = walk(av[3], inside_big)
                if found:
                    return found
            elif name in ("ASSERT", "ASSERT_NOT", "ATOMIC_GROUP"):
                found = walk(av[1] if name != "ATOMIC_GROUP" else av, inside_big)
                if found:
                    return found
        return None

    return walk(list(parsed), False)


class SpecError(ValueError):
    pass


def _patterns(raw: Any, what: str) -> List["re.Pattern[str]"]:
    if raw in (None, []):
        return []
    if not isinstance(raw, list) or len(raw) > MAX_PATTERNS:
        raise SpecError(f"{what}: at most {MAX_PATTERNS} patterns")
    out = []
    for p in raw:
        if not isinstance(p, str) or not p or len(p) > MAX_PATTERN_LEN or regex_danger(p):
            raise SpecError(f"{what}: unsafe or invalid pattern")
        try:
            out.append(re.compile(p))
        except re.error as exc:
            raise SpecError(f"{what}: {exc}") from exc
    return out


@dataclass
class Compiled:
    interval: int
    process: Optional[Dict[str, Any]]
    log_path: Optional[str]
    done: List["re.Pattern[str]"] = field(default_factory=list)
    error: List["re.Pattern[str]"] = field(default_factory=list)
    progress: Optional["re.Pattern[str]"] = None
    stall_seconds: Optional[int] = None
    context_lines: int = 0                  # > 0: keep this many of the log's last lines when the job fails or exits


def validate_spec(spec: Dict[str, Any]) -> Compiled:
    """Re-check a spec from the backend (never trust it blindly) and compile its patterns."""
    if not isinstance(spec, dict):
        raise SpecError("a watch spec must be an object")
    interval = spec.get("interval_seconds", 30)
    if not isinstance(interval, int) or not MIN_INTERVAL <= interval <= MAX_INTERVAL:
        raise SpecError(f"interval_seconds must be {MIN_INTERVAL}..{MAX_INTERVAL}")
    proc, log = spec.get("process"), spec.get("log")
    if not proc and not log:
        raise SpecError("nothing to watch")
    if proc and not (proc.get("pid") or proc.get("name") or proc.get("cmdline_contains")):
        raise SpecError("process: needs a pid, name or cmdline_contains")
    c = Compiled(interval=interval, process=proc or None, log_path=(log or {}).get("path"))
    if log:
        if not isinstance(log.get("path"), str) or ".." in log["path"].split("/"):
            raise SpecError("log: bad path")
        c.done = _patterns(log.get("done_patterns"), "done_patterns")
        c.error = _patterns(log.get("error_patterns"), "error_patterns")
        if log.get("progress_pattern"):
            c.progress = _patterns([log["progress_pattern"]], "progress_pattern")[0]
            if not c.progress.groupindex:
                raise SpecError("progress_pattern needs a named group")
        st = log.get("stall_seconds")
        c.stall_seconds = int(st) if isinstance(st, (int, float)) and st >= 30 else None
    if spec.get("context_on_failure") is True:
        n = spec.get("context_lines", 20)
        if not log or not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 50:
            raise SpecError("failure context needs a log file and 1..50 lines")
        c.context_lines = n
    return c


@dataclass
class WatchState:
    offset: Optional[int] = None            # where in the log we have read to (None = not started: begin at the end)
    seen_running: bool = False
    process_missing: int = 0
    log_missing: int = 0
    progress: Dict[str, str] = field(default_factory=dict)
    last_ticks: Optional[Tuple[float, float]] = None      # (cpu ticks, wall time) for cpu%
    final: Optional[Dict[str, Any]] = None  # a terminal report, repeated until the backend removes the watch


# ----------------------------------------------------------------------------- processes

CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


class ProcessLister:
    """Reads /proc (``root`` is injectable for tests). Matching is done here: the command line is never reported."""

    def __init__(self, root: str = "/proc") -> None:
        self.root = root

    def _read(self, pid: str, name: str) -> str:
        with open(os.path.join(self.root, pid, name), "rb") as f:
            return f.read().decode("utf-8", "replace")

    def _boot_time(self) -> float:
        try:
            for line in open(os.path.join(self.root, "stat")):
                if line.startswith("btime"):
                    return float(line.split()[1])
        except OSError:
            pass
        return 0.0

    def find(self, target: Dict[str, Any], *, now: float) -> Optional[Dict[str, Any]]:
        want_pid, name, contains = target.get("pid"), target.get("name"), target.get("cmdline_contains")
        me = str(os.getpid())
        best: Optional[Dict[str, Any]] = None
        try:
            entries = os.listdir(self.root)
        except OSError:
            return None
        for pid in entries:
            if not pid.isdigit() or pid == me or (want_pid and int(pid) != int(want_pid)):
                continue
            try:
                comm = self._read(pid, "comm").strip()
                cmdline = self._read(pid, "cmdline").replace("\x00", " ").strip()
            except OSError:
                continue
            if name and not (comm == name[:15] or os.path.basename(cmdline.split(" ")[0]) == name):
                continue
            if contains and contains not in cmdline:
                continue
            try:
                stat = self._read(pid, "stat")
                fields = stat[stat.rindex(")") + 2:].split()      # after "(comm)": state is fields[0]
                if fields[0] in ("Z", "X"):
                    continue                                       # a zombie is gone for our purposes
                ticks = float(fields[11]) + float(fields[12])      # utime + stime
                started = float(fields[19]) / CLK_TCK + self._boot_time()
                rss_pages = int(self._read(pid, "statm").split()[1])
            except (OSError, ValueError, IndexError):
                continue
            info = {"pid": int(pid), "name": comm, "ticks": ticks, "started": started,
                    "rss_mb": rss_pages * (os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096) / 1048576}
            if best is None or info["started"] < best["started"]:
                best = info                                        # several matches: the oldest is the job itself
        return best


# ----------------------------------------------------------------------------- the check

def _tail_lines(path: str, st: WatchState, first: bool) -> Tuple[List[str], int, float]:
    s = os.stat(path)
    size, mtime = s.st_size, s.st_mtime
    if st.offset is None or size < st.offset:                      # first look, or the log was rotated/truncated
        start = max(0, size - READ_BYTES) if first or st.offset is None else 0
        history_only = st.offset is None
        st.offset = size if history_only else 0
        if history_only:
            return _read(path, start, size), size, mtime           # only for progress: not matched against patterns
        start = 0
    else:
        start = max(st.offset, size - READ_BYTES)
    lines = _read(path, start, size)
    st.offset = size
    return lines, size, mtime


def _read(path: str, start: int, end: int) -> List[str]:
    if end <= start:
        return []
    with open(path, "rb") as f:
        f.seek(start)
        text = f.read(end - start).decode("utf-8", "replace")
    parts = _SPLIT.split(text)
    return [p[:MAX_LINE] for p in parts[-MAX_LINES:] if p]


compile_patterns = _patterns        # public name: the same bounds are used for channel redaction patterns


def evaluate(spec: Compiled, st: WatchState, *, now: float, procs: Optional[ProcessLister] = None,
             path_refusal: Optional[Callable[[str], Optional[str]]] = None) -> Dict[str, Any]:
    """Run one check. Returns the report body (condition, process, log, progress, detail, matched)."""
    if st.final is not None:
        return st.final
    report: Dict[str, Any] = {"condition": "ok"}

    def finish(cond: str, detail: str, matched: Optional[str] = None) -> Dict[str, Any]:
        report.update(condition=cond, detail=detail)
        if matched:
            report["matched"] = matched[:300]
        if st.progress:
            report["progress"] = dict(st.progress)
        if cond in ("finished", "error"):
            st.final = report
        return report

    # ---- the log first: a line that says "Traceback" beats "the process exited"
    log_info: Optional[Dict[str, Any]] = None
    if spec.log_path:
        refusal = path_refusal(spec.log_path) if path_refusal else None
        if refusal:
            return finish("error", f"cannot watch {os.path.basename(spec.log_path)}: {refusal}")
        first = st.offset is None
        try:
            lines, size, mtime = _tail_lines(spec.log_path, st, first)
            st.log_missing = 0
            log_info = {"size": size, "idle_seconds": max(0, int(now - mtime))}
            for line in lines:
                if spec.progress:
                    m = spec.progress.search(line)
                    if m:
                        st.progress = {k: v for k, v in m.groupdict().items() if v is not None}
                if first:
                    continue                                          # history: progress only, no alarms
                for p in spec.error:
                    if p.search(line):
                        report["log"] = log_info
                        return finish("error", "an error pattern matched in the log", line.strip())
                for p in spec.done:
                    if p.search(line):
                        report["log"] = log_info
                        return finish("finished", "the log says it is done", line.strip())
            report["log"] = log_info
        except FileNotFoundError:
            st.log_missing += 1
            if not spec.process and st.log_missing >= LOG_MISSING_LIMIT:
                return finish("error", f"the log file {os.path.basename(spec.log_path)} does not exist")
            report["detail"] = "the log file does not exist yet"
        except OSError as exc:
            return finish("error", f"cannot read the log: {exc.strerror or exc}")

    # ---- the process
    if spec.process:
        found = (procs or ProcessLister()).find(spec.process, now=now)
        if found:
            st.seen_running, st.process_missing = True, 0
            cpu = None
            if st.last_ticks and now > st.last_ticks[1]:
                cpu = max(0.0, (found["ticks"] - st.last_ticks[0]) / CLK_TCK / (now - st.last_ticks[1]) * 100)
            st.last_ticks = (found["ticks"], now)
            report["process"] = {"running": True, "pid": found["pid"], "name": found["name"],
                                 "rss_mb": round(found["rss_mb"], 1), "uptime_seconds": int(max(0, now - found["started"])),
                                 **({"cpu_percent": round(cpu, 1)} if cpu is not None else {})}
        else:
            st.last_ticks = None
            report["process"] = {"running": False}
            if st.seen_running:
                return finish("finished", "the process exited")
            st.process_missing += 1
            if st.process_missing >= NOT_FOUND_LIMIT:
                return finish("error", "the process was never found running")
            report["condition"] = "not_found"
    if st.progress:
        report["progress"] = dict(st.progress)

    # ---- stalled: running (or no process to ask) but the log has gone quiet
    if spec.stall_seconds and log_info and log_info["idle_seconds"] > spec.stall_seconds and report["condition"] == "ok":
        report["condition"] = "stalled"
    return report
