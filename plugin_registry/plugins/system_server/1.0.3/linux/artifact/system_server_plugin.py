"""system_server: what a SERVER device is doing (CPU, memory, disks, processes, services) and a few safe actions.

Python, standard library only (reads ``/proc``), so there is nothing to install. Results follow
plugin_registry/interface/CONTRACT.md: ``{"ok": true, ...}`` or ``{"ok": false, "error": code, "message": ..., "hint"?}``.

Safety rules that hold whatever the caller asks:

* nothing here runs a shell: ``systemctl`` is called with a fixed argument list and a validated unit name;
* command lines are shown with secrets blanked (``--password x``, ``token=...``) and cut short;
* ``process.kill`` only signals a process owned by the same user as this agent, never PID 1, never the agent or its
  parent, and only with TERM, KILL, HUP or INT;
* ``network.check`` only opens a TCP connection and closes it; it sends nothing.
"""
from __future__ import annotations

import asyncio
import os
import platform
import pwd
import re
import shutil
import signal
import socket
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

CAPABILITIES = ("system.info", "system.cpu", "system.memory", "system.disk", "process.list", "process.kill",
                "network.check", "service.status")

PROC = "/proc"
DEFAULT_LIST, MAX_LIST = 20, 200
CMD_MAX = 200
SIGNALS = {"TERM": signal.SIGTERM, "KILL": signal.SIGKILL, "HUP": signal.SIGHUP, "INT": signal.SIGINT}
UNIT = re.compile(r"^[A-Za-z0-9_.@:-]{1,100}$")
HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._:-]{0,252}[A-Za-z0-9])?$")
PSEUDO_FS = frozenset({"proc", "sysfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "securityfs", "debugfs", "tracefs",
                       "configfs", "fusectl", "mqueue", "hugetlbfs", "pstore", "bpf", "autofs", "binfmt_misc", "nsfs",
                       "squashfs", "ramfs", "efivarfs", "fuse.gvfsd-fuse", "fuse.portal"})
# --flag value / --flag=value / name=value where the name says it is a secret
_SECRET = re.compile(r"(?i)((?:pass(?:word|wd)?|token|secret|api[-_]?key|auth|credential|private[-_]?key)[\w-]*)"
                     r"(\s*[=:]\s*|\s+)((?:bearer|basic)\s+)?(\S+)")


def _fail(code: str, message: str, hint: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "error": code, "message": message}
    if hint:
        out["hint"] = hint
    out.update(extra)
    return out


def redact(text: str) -> str:
    return _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3) or ''}***", text)


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(int(value), high))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------------------------------- cpu, memory, disk

def _meminfo() -> Dict[str, int]:
    out: Dict[str, int] = {}
    for line in _read(f"{PROC}/meminfo").splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            out[key] = int(parts[0]) * (1024 if len(parts) > 1 and parts[1].lower() == "kb" else 1)
    return out


def _mb(n: float) -> float:
    return round(n / (1024 * 1024), 1)


def _memory(_: Dict[str, Any]) -> Dict[str, Any]:
    m = _meminfo()
    total, avail = m.get("MemTotal", 0), m.get("MemAvailable", m.get("MemFree", 0))
    swap_total, swap_free = m.get("SwapTotal", 0), m.get("SwapFree", 0)
    used = total - avail
    return {"ok": True, "total_mb": _mb(total), "available_mb": _mb(avail), "used_mb": _mb(used),
            "used_percent": round(100.0 * used / total, 1) if total else 0.0,
            "swap_total_mb": _mb(swap_total), "swap_used_mb": _mb(swap_total - swap_free)}


def _cpu_times() -> Tuple[int, int]:
    """(busy, total) jiffies over all cores."""
    fields = [int(x) for x in _read(f"{PROC}/stat").splitlines()[0].split()[1:]]
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    return sum(fields) - idle, sum(fields)


def _cpu(_: Dict[str, Any]) -> Dict[str, Any]:
    b1, t1 = _cpu_times()
    time.sleep(0.25)
    b2, t2 = _cpu_times()
    load = os.getloadavg()
    return {"ok": True, "cores": os.cpu_count() or 1, "usage_percent": round(100.0 * (b2 - b1) / (t2 - t1), 1) if t2 > t1 else 0.0,
            "load_1m": round(load[0], 2), "load_5m": round(load[1], 2), "load_15m": round(load[2], 2)}


def _gb(n: float) -> float:
    return round(n / (1024 ** 3), 2)


def _disk(params: Dict[str, Any]) -> Dict[str, Any]:
    wanted = params.get("path")
    if wanted is not None:
        if not isinstance(wanted, str) or not wanted.startswith("/") or "\x00" in wanted:
            return _fail("bad_parameter", "'path' must be an absolute path.")
        mounts = [(wanted, "", wanted)]
    else:
        mounts, seen = [], set()
        for line in _read(f"{PROC}/mounts").splitlines():
            parts = line.split()
            if len(parts) < 3 or parts[2] in PSEUDO_FS or parts[0] in seen or not parts[1].startswith("/"):
                continue
            seen.add(parts[0])
            mounts.append((parts[1].replace("\\040", " "), parts[2], parts[0]))
    disks: List[Dict[str, Any]] = []
    for mount, fstype, device in mounts:
        try:
            u = shutil.disk_usage(mount)
        except OSError:
            continue
        if u.total == 0:
            continue
        disks.append({"mount": mount, "filesystem": fstype or "-", "total_gb": _gb(u.total), "used_gb": _gb(u.used),
                      "free_gb": _gb(u.free), "used_percent": round(100.0 * u.used / u.total, 1)})
    if wanted is not None and not disks:
        return _fail("file_not_found", f"'{wanted}' does not exist or cannot be measured.")
    rows = [f"{d['mount']}\t{d['filesystem']}\t{d['total_gb']}\t{d['used_gb']}\t{d['free_gb']}\t{d['used_percent']}"
            for d in disks]
    # entries: mount\tfs\ttotal_gb\tused_gb\tfree_gb\tused% (kept for older planners); disks: the same rows as objects.
    return {"ok": True, "count": len(rows), "entries": "".join(r + "\n" for r in rows), "disks": disks}


def _info(_: Dict[str, Any]) -> Dict[str, Any]:
    model = ""
    try:
        for line in _read(f"{PROC}/cpuinfo").splitlines():
            if line.startswith("model name"):
                model = line.partition(":")[2].strip()
                break
    except OSError:
        pass
    try:
        uptime = float(_read(f"{PROC}/uptime").split()[0])
    except (OSError, ValueError, IndexError):
        uptime = 0.0
    return {"ok": True, "hostname": socket.gethostname(), "os": platform.platform(), "kernel": platform.release(),
            "architecture": platform.machine(), "cpu_model": model, "cores": os.cpu_count() or 1,
            "uptime_seconds": int(uptime), "python": platform.python_version()}


# --------------------------------------------------------------------------------------------------------- processes

try:
    _TICKS = os.sysconf("SC_CLK_TCK")
    _PAGE = os.sysconf("SC_PAGE_SIZE")
except (ValueError, OSError):
    _TICKS, _PAGE = 100, 4096


def _user(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _snapshot() -> Dict[int, Dict[str, Any]]:
    procs: Dict[int, Dict[str, Any]] = {}
    for name in os.listdir(PROC):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            raw = _read(f"{PROC}/{pid}/stat")
            tail = raw[raw.rindex(")") + 2:].split()
            comm = raw[raw.index("(") + 1:raw.rindex(")")]
            rss = int(_read(f"{PROC}/{pid}/statm").split()[1]) * _PAGE
            uid = os.stat(f"{PROC}/{pid}").st_uid
            try:
                cmd = _read(f"{PROC}/{pid}/cmdline").replace("\x00", " ").strip()
            except OSError:
                cmd = ""
        except (OSError, ValueError, IndexError):
            continue                                              # it ended while we looked
        procs[pid] = {"pid": pid, "name": comm, "state": tail[0], "cpu_ticks": int(tail[11]) + int(tail[12]), "rss": rss,
                      "uid": uid, "command": redact(cmd or f"[{comm}]")[:CMD_MAX]}
    return procs


def _process_list(params: Dict[str, Any]) -> Dict[str, Any]:
    sort = params.get("sort") or "memory"
    if sort not in ("cpu", "memory", "pid", "name"):
        return _fail("bad_parameter", "'sort' must be cpu, memory, pid or name.")
    limit = _int(params.get("limit"), DEFAULT_LIST, 1, MAX_LIST)
    first = _snapshot()
    interval = 0.3
    time.sleep(interval)
    second = _snapshot()
    rows = []
    for pid, p in second.items():
        before = first.get(pid)
        p["cpu"] = round(100.0 * (p["cpu_ticks"] - before["cpu_ticks"]) / _TICKS / interval, 1) if before else 0.0
        rows.append(p)
    needle = str(params["name"]).lower() if params.get("name") else None
    user = params.get("user")
    if needle:
        rows = [r for r in rows if needle in r["name"].lower() or needle in r["command"].lower()]
    if user:
        rows = [r for r in rows if _user(r["uid"]) == user]
    keys = {"cpu": lambda r: (-r["cpu"], r["pid"]), "memory": lambda r: (-r["rss"], r["pid"]),
            "pid": lambda r: r["pid"], "name": lambda r: (r["name"].lower(), r["pid"])}
    rows.sort(key=keys[sort])
    processes = [{"pid": r["pid"], "user": _user(r["uid"]), "cpu_percent": r["cpu"], "memory_mb": _mb(r["rss"]),
                  "state": r["state"], "name": r["name"], "command": r["command"]} for r in rows[:limit]]
    lines = [f"{p['pid']}\t{p['user']}\t{p['cpu_percent']}\t{p['memory_mb']}\t{p['state']}\t{p['name']}\t{p['command']}"
             for p in processes]
    # entries: pid\tuser\tcpu%\trss_mb\tstate\tname\tcommand (kept for older planners); processes: the same rows as objects.
    return {"ok": True, "total": len(rows), "count": len(lines), "truncated": len(rows) > limit,
            "entries": "".join(line + "\n" for line in lines), "processes": processes}


def _kill(params: Dict[str, Any]) -> Dict[str, Any]:
    try:
        pid = int(params.get("pid"))
    except (TypeError, ValueError):
        return _fail("missing_required_param", "Missing required parameter: pid (a number)")
    name = str(params.get("signal") or "TERM").upper().removeprefix("SIG")
    if name not in SIGNALS:
        return _fail("bad_parameter", f"'signal' must be one of {', '.join(SIGNALS)}.")
    if pid <= 1 or pid in (os.getpid(), os.getppid()):
        return _fail("refused", "That process is PID 1 or the PAI agent itself; PAI will not signal it.")
    try:
        owner = os.stat(f"{PROC}/{pid}").st_uid
        comm = _read(f"{PROC}/{pid}/comm").strip()
    except OSError:
        return _fail("process_not_found", f"There is no process {pid}.")
    if owner != os.getuid():
        return _fail("permission_denied", f"Process {pid} belongs to {_user(owner)}, not to the user running the PAI agent.")
    try:
        os.kill(pid, SIGNALS[name])
    except ProcessLookupError:
        return _fail("process_not_found", f"Process {pid} ended already.")
    except PermissionError:
        return _fail("permission_denied", f"PAI may not signal process {pid}.")
    return {"ok": True, "pid": pid, "name": comm, "signal": name}


# ------------------------------------------------------------------------------------------------ network and services

def _network_check(params: Dict[str, Any]) -> Dict[str, Any]:
    host = params.get("host")
    if not isinstance(host, str) or not HOST.fullmatch(host):
        return _fail("bad_parameter", "'host' must be a host name or an IP address.")
    port = _int(params.get("port"), 443, 1, 65535)
    timeout = _int(params.get("timeout"), 5, 1, 10)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return {"ok": True, "host": host, "port": port, "resolved": False, "reachable": False, "error": str(exc)}
    addresses = sorted({i[4][0] for i in infos})
    start = time.monotonic()
    try:
        with socket.create_connection((addresses[0], port), timeout=timeout):
            pass
    except OSError as exc:
        return {"ok": True, "host": host, "port": port, "resolved": True, "addresses": addresses, "reachable": False,
                "error": exc.strerror or str(exc)}
    return {"ok": True, "host": host, "port": port, "resolved": True, "addresses": addresses, "reachable": True,
            "latency_ms": round((time.monotonic() - start) * 1000, 1)}


def _systemctl(*args: str) -> Optional[subprocess.CompletedProcess]:
    exe = shutil.which("systemctl")
    if exe is None:
        return None
    return subprocess.run([exe, *args], capture_output=True, text=True, timeout=10, check=False,
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"})


def _service(params: Dict[str, Any]) -> Dict[str, Any]:
    unit = params.get("name")
    try:
        if unit in (None, ""):
            done = _systemctl("list-units", "--failed", "--no-legend", "--no-pager", "--plain")
            if done is None:
                return _fail("systemctl_not_available", "This server does not use systemd (no systemctl).")
            lines = [" ".join(line.split()[:4]) for line in done.stdout.splitlines() if line.strip()]
            return {"ok": True, "failed_count": len(lines), "failed": "".join(line + "\n" for line in lines)}
        if not isinstance(unit, str) or not UNIT.fullmatch(unit):
            return _fail("bad_parameter", "'name' must be a service name such as nginx or nginx.service.")
        done = _systemctl("show", unit, "--no-pager", "-p", "LoadState,ActiveState,SubState,Description,MainPID,Result,"
                          "ActiveEnterTimestamp")
    except subprocess.TimeoutExpired:
        return _fail("timeout", "systemctl did not answer in time.")
    if done is None:
        return _fail("systemctl_not_available", "This server does not use systemd (no systemctl).")
    info = dict(line.partition("=")[::2] for line in done.stdout.splitlines() if "=" in line)
    if info.get("LoadState") == "not-found":
        return _fail("service_not_found", f"There is no service called '{unit}'.")
    return {"ok": True, "name": unit, "active": info.get("ActiveState") == "active", "state": info.get("ActiveState", ""),
            "sub_state": info.get("SubState", ""), "description": info.get("Description", ""),
            "main_pid": int(info.get("MainPID") or 0), "result": info.get("Result", ""),
            "since": info.get("ActiveEnterTimestamp", "")}


_OPS = {"system.info": _info, "system.cpu": _cpu, "system.memory": _memory, "system.disk": _disk,
        "process.list": _process_list, "process.kill": _kill, "network.check": _network_check,
        "service.status": _service}


class SystemServerPlugin:
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    def describe(self) -> Dict[str, Any]:
        return {"name": "system_server", "capabilities": list(CAPABILITIES), "permissions": ["server", "network", "process"]}

    async def invoke(self, capability: str, parameters: Dict[str, Any]) -> Dict[str, Any]:
        op = _OPS.get(capability)
        if op is None:
            return _fail("unknown_capability", f"Unknown capability: {capability}")
        params = parameters if isinstance(parameters, dict) else {}
        try:
            return await asyncio.to_thread(op, params)
        except OSError as exc:
            return _fail("system_error", f"Could not read the system state: {exc.strerror or exc}")

    async def shutdown(self) -> None:
        return None


def create_plugin(config: Optional[Dict[str, Any]] = None) -> SystemServerPlugin:
    return SystemServerPlugin(config)
