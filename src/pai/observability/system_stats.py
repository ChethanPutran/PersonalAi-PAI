"""Host CPU / memory / GPU figures and the local LLM server's own load, for the admin Resources page.

Read-only and best effort: every probe that is missing (no GPU, not Linux, the model server is down) reports ``None`` or
an empty list, never raises. ``nvidia-smi`` is run with a fixed argument list (no shell, nothing from a request). The
LLM server is reached only at the base URL of the configured ``local`` provider, ``/metrics`` (vLLM's Prometheus page).
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from typing import Any

GPU_CSV_FIELDS = 8  # fields per nvidia-smi csv line
CPU_IOWAIT_INDEX = 4  # /proc/stat cpu line: user nice system idle iowait ...
HTTP_OK = 200

_GPU_FIELDS = "index,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit"
_VLLM_GAUGES = {  # metric name -> field (names differ a little between vLLM versions)
    "vllm:num_requests_running": "requests_running",
    "vllm:num_requests_waiting": "requests_waiting",
    "vllm:gpu_cache_usage_perc": "kv_cache_percent",
    "vllm:kv_cache_usage_perc": "kv_cache_percent",
    "process_resident_memory_bytes": "rss_bytes",  # prometheus_client's own process figures: the server's API process,
    "process_cpu_seconds_total": "cpu_seconds",  # so it works when the server runs in another container
}
_METRIC_LINE = re.compile(r"^([A-Za-z_:][A-Za-z0-9_:]*)(?:\{[^}]*\})?\s+([-+0-9.eE]+|NaN|[+-]Inf)\s*$")


def _num(text: str) -> float | None:
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def parse_gpus(csv_text: str) -> list[dict[str, Any]]:
    """`nvidia-smi --query-gpu=... --format=csv,noheader,nounits` -> one dict per GPU."""
    out: list[dict[str, Any]] = []
    for line in csv_text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < GPU_CSV_FIELDS:
            continue
        idx = _num(parts[0])
        if idx is None:
            continue
        out.append(
            {
                "index": int(idx),
                "name": parts[1],
                "utilization_percent": _num(parts[2]),
                "memory_used_mb": _num(parts[3]),
                "memory_total_mb": _num(parts[4]),
                "temperature_c": _num(parts[5]),
                "power_w": _num(parts[6]),
                "power_limit_w": _num(parts[7]),
            }
        )
    return out


def parse_vllm_metrics(text: str) -> dict[str, float | None]:
    """Pull the load figures out of vLLM's Prometheus text. Missing ones stay None."""
    found: dict[str, float | None] = {
        "requests_running": None,
        "requests_waiting": None,
        "kv_cache_percent": None,
        "rss_bytes": None,
        "cpu_seconds": None,
    }
    for line in text.splitlines():
        m = _METRIC_LINE.match(line)
        if not m or m.group(1) not in _VLLM_GAUGES:
            continue
        field, value = _VLLM_GAUGES[m.group(1)], _num(m.group(2))
        if value is None:
            continue
        found[field] = value * 100 if field == "kv_cache_percent" and value <= 1 else value
    return found


def metrics_url(base_url: str) -> str:
    """`http://host:8001/v1` -> `http://host:8001/metrics` (vLLM serves its metrics at the server root)."""
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    return f"{root}/metrics"


def _read(path: str) -> str:
    with open(path) as f:
        return f.read()


def _cpu_times() -> tuple[float, float] | None:
    """(busy, total) jiffies of the whole host."""
    try:
        parts = [float(x) for x in _read("/proc/stat").splitlines()[0].split()[1:]]
    except (OSError, ValueError, IndexError):
        return None
    idle = parts[3] + (parts[4] if len(parts) > CPU_IOWAIT_INDEX else 0)
    return sum(parts) - idle, sum(parts)


def _meminfo() -> dict[str, float | None]:
    vals: dict[str, float] = {}
    try:
        for line in _read("/proc/meminfo").splitlines():
            k, _, rest = line.partition(":")
            if k in ("MemTotal", "MemAvailable"):
                vals[k] = int(rest.split()[0]) / 1024
    except (OSError, ValueError, IndexError):
        pass
    total, avail = vals.get("MemTotal"), vals.get("MemAvailable")
    return {"total_mb": total, "used_mb": (total - avail) if total is not None and avail is not None else None}


def classify(cmdline: str, pid: int, own_pid: int) -> str | None:
    """Which PAI component a process belongs to, from its command line (None = not ours)."""
    if "vllm" in cmdline:
        return "LLM server"
    if pid == own_pid or "pai.server" in cmdline or "pai/server" in cmdline:
        return "PAI backend"
    if "pai_device" in cmdline or "pai-device" in cmdline:
        return "Device agent"
    for needle, name in (("neo4j", "Neo4j"), ("nats-server", "NATS"), ("chromadb", "ChromaDB")):
        if needle in cmdline:
            return name
    return None


_SECRET_ARG = re.compile(r"(?i)(--?[\w-]*(?:key|token|secret|password|passwd)[\w-]*)(=|\s+)\S+")


def safe_command(cmdline: str, limit: int = 200) -> str:
    """The command line for display: values of key/token/secret/password options hidden, cut to `limit` characters."""
    text = _SECRET_ARG.sub(lambda m: f"{m.group(1)}{m.group(2)}***", cmdline.strip())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _scan_processes() -> dict[int, tuple[str, float, float, str, int]]:
    """pid -> (component, cpu jiffies, rss MB, command, threads) for every local process of a PAI component."""
    out: dict[int, tuple[str, float, float, str, int]] = {}
    page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    own = os.getpid()
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            cmd = _read(f"/proc/{pid}/cmdline").replace("\0", " ")
            comp = classify(cmd, int(pid), own)
            if comp is None:
                continue
            stat = _read(f"/proc/{pid}/stat").rsplit(")", 1)[1].split()
            jiffies = float(stat[11]) + float(stat[12])  # utime + stime
            rss = int(_read(f"/proc/{pid}/statm").split()[1]) * page / 1048576
            threads = int(stat[17])
        except (OSError, ValueError, IndexError):
            continue
        out[int(pid)] = (comp, jiffies, rss, safe_command(cmd), threads)
    return out


async def _gpu_memory_by_pid() -> dict[int, float]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {}
    try:
        proc = await asyncio.create_subprocess_exec(
            exe,
            "--query-compute-apps=pid,used_memory",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=4)
    except (TimeoutError, OSError):
        return {}
    out: dict[int, float] = {}
    for line in stdout.decode("utf-8", "replace").splitlines():
        pid, _, mem = line.partition(",")
        p, m = _num(pid.strip()), _num(mem.strip())
        if p is not None and m is not None:
            out[int(p)] = out.get(int(p), 0.0) + m
    return out


async def _gpus() -> list[dict[str, Any]]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        proc = await asyncio.create_subprocess_exec(
            exe,
            f"--query-gpu={_GPU_FIELDS}",
            "--format=csv,noheader,nounits",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=4)
    except (TimeoutError, OSError):
        return []
    return parse_gpus(stdout.decode("utf-8", "replace"))


async def _llm_metrics(base_url: str) -> dict[str, float | None] | None:
    try:
        import httpx

        async with httpx.AsyncClient(timeout=1.5) as client:
            r = await client.get(metrics_url(base_url))
        return parse_vllm_metrics(r.text) if r.status_code == HTTP_OK else None
    except Exception:  # noqa: BLE001 - an unreachable or odd LLM server just means no metrics
        return None


class SystemSampler:
    """Keeps the previous CPU reading so a percentage can be worked out between two calls."""

    def __init__(self) -> None:
        self._cpu: tuple[float, float] | None = None
        self._llm_cpu: tuple[float, float] | None = None  # (server cpu seconds, wall clock)
        self._proc: dict[int, tuple[float, float]] = {}  # pid -> (jiffies, wall clock)
        self._hz = float(os.sysconf("SC_CLK_TCK")) if hasattr(os, "sysconf") else 100.0

    def _host_cpu_percent(self) -> float | None:
        now = _cpu_times()
        prev, self._cpu = self._cpu, now
        if now is None or prev is None or now[1] <= prev[1]:
            return None
        return round(100 * (now[0] - prev[0]) / (now[1] - prev[1]), 1)

    def _components(self, gpu_mem: dict[int, float]) -> list[dict[str, Any]]:
        procs, t = _scan_processes(), time.monotonic()
        prev, self._proc = self._proc, {pid: (v[1], t) for pid, v in procs.items()}
        agg: dict[str, dict[str, Any]] = {}
        for pid, (comp, jiffies, rss, cmd, threads) in procs.items():
            c = agg.setdefault(
                comp,
                {
                    "name": comp,
                    "processes": 0,
                    "cpu_percent": 0.0,
                    "rss_mb": 0.0,
                    "threads": 0,
                    "gpu_memory_mb": None,
                    "details": [],
                },
            )
            cpu = 0.0
            if pid in prev and t > prev[pid][1]:
                cpu = 100 * (jiffies - prev[pid][0]) / self._hz / (t - prev[pid][1])
            gpu = gpu_mem.get(pid)
            c["processes"] += 1
            c["rss_mb"] += rss
            c["cpu_percent"] += cpu
            c["threads"] += threads
            if gpu is not None:
                c["gpu_memory_mb"] = (c["gpu_memory_mb"] or 0.0) + gpu
            c["details"].append(
                {
                    "pid": pid,
                    "command": cmd,
                    "cpu_percent": round(cpu, 1),
                    "rss_mb": round(rss, 1),
                    "threads": threads,
                    "gpu_memory_mb": gpu,
                }
            )
        for c in agg.values():
            c["cpu_percent"], c["rss_mb"] = round(c["cpu_percent"], 1), round(c["rss_mb"], 1)
            c["details"].sort(key=lambda d: -d["rss_mb"])
        return sorted(agg.values(), key=lambda c: -c["rss_mb"])

    def _llm_remote(self, metrics: dict[str, float | None] | None) -> dict[str, Any] | None:
        """CPU % and memory of the LLM server from its own /metrics (works across containers and machines)."""
        if not metrics or metrics.get("rss_bytes") is None:
            return None
        now, cpu_s, pct = time.monotonic(), metrics.get("cpu_seconds"), None
        prev, self._llm_cpu = self._llm_cpu, (None if cpu_s is None else (cpu_s, now))
        if prev and cpu_s is not None and now > prev[1] and cpu_s >= prev[0]:
            pct = round(100 * (cpu_s - prev[0]) / (now - prev[1]), 1)
        return {"rss_mb": round(metrics["rss_bytes"] / 1048576, 1), "cpu_percent": pct}

    async def sample(
        self, llm_base_url: str | None = None, llm_model: str = "", llm_gpu_indexes: list[int] | None = None
    ) -> dict[str, Any]:
        gpus, gpu_mem, metrics = await asyncio.gather(
            _gpus(), _gpu_memory_by_pid(), _llm_metrics(llm_base_url) if llm_base_url else asyncio.sleep(0, None)
        )
        try:
            load: list[float] | None = [round(x, 2) for x in os.getloadavg()]
        except OSError:
            load = None
        mem = _meminfo()
        llm: dict[str, Any] | None = None
        if llm_base_url:
            llm = {
                "base_url_set": True,
                "model": llm_model,
                "reachable": metrics is not None,
                "metrics": metrics,
                "server": self._llm_remote(metrics),
                "gpus": [g for g in gpus if g["index"] in (llm_gpu_indexes or [])],
            }
        return {
            "cpu": {"percent": self._host_cpu_percent(), "cores": os.cpu_count(), "load": load},
            "memory": mem,
            "gpus": gpus,
            "llm_server": llm,
            "components": await asyncio.to_thread(self._components, gpu_mem),
        }


def gpu_indexes_from_env(value: str | None) -> list[int]:
    """`PAI_LLM_GPU_INDEXES="0,1"` -> [0, 1]; anything that is not a number is ignored."""
    out: list[int] = []
    for part in (value or "").split(","):
        if part.strip().isdigit():
            out.append(int(part.strip()))
    return out
