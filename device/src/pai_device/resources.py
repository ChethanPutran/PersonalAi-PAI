"""Resource figures this device reports on its heartbeat: CPU, memory, disk, GPU, network, battery and PAI's own
footprint. Wire contract: ``sample()`` / ``profile()`` return exactly the layout the backend validates
(``pai.devices.resources.sanitize_sample``); anything that cannot be measured is ``None``, never a made-up 0.

Cheap by design: ``cpu_percent`` is non-blocking, the GPU is asked through ``nvidia-smi`` (3 s limit, and a missing
program is remembered so it is not looked for again), and nothing here ever raises into the heartbeat. Only
aggregates leave the device: no process names, paths or command lines.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_MIN_NET_SAMPLE_SECONDS = 0.5  # a shorter window gives a meaningless network rate
_GPU_QUERY_FIELDS = 4  # fields per nvidia-smi csv row

logger = logging.getLogger(__name__)

try:  # optional: without it the agent still runs, it just reports nothing
    import psutil
except Exception:  # noqa: BLE001  # pragma: no cover - psutil is optional; any import failure disables reporting
    psutil = None  # type: ignore[assignment]

SCHEMA_VERSION = 1
_GPU_RETRY_SECONDS = 600.0


def available() -> bool:
    return psutil is not None


class ResourceCollector:
    def __init__(self, disk_path: Path | None = None, tasks: Callable[[], int | None] | None = None) -> None:
        self._disk_path = str(disk_path or Path.home())
        self._tasks = tasks
        self._net_last: tuple[float, int, int] | None = None
        self._gpu_cmd = shutil.which("nvidia-smi")
        self._gpu_retry_at = 0.0
        self._proc = None
        if psutil is not None:
            try:
                self._proc = psutil.Process()
                psutil.cpu_percent(None)  # prime: the first reading is meaningless
                self._proc.cpu_percent(None)
            except Exception:  # noqa: BLE001 - psutil may fail on odd platforms; reporting is simply off
                self._proc = None

    # ---- static
    def profile(self) -> dict[str, Any] | None:
        if psutil is None:
            return None
        try:
            return {
                "cpu_model": _cpu_model(),
                "cores": psutil.cpu_count(logical=True),
                "ram_total": psutil.virtual_memory().total,
                "disk_total": _safe(lambda: psutil.disk_usage(self._disk_path).total),
                "gpus": [{"name": g["name"], "mem_total": g["mem_total"]} for g in self._gpus()],
                "has_battery": _safe(psutil.sensors_battery) is not None,
                "os": f"{platform.system()} {platform.release()}".strip(),
            }
        except Exception:
            logger.debug("profile failed", exc_info=True)
            return None

    # ---- live
    def sample(self, rtt_ms: float | None = None) -> dict[str, Any] | None:
        if psutil is None:
            return None
        try:
            mem = psutil.virtual_memory()
            disk = _safe(lambda: psutil.disk_usage(self._disk_path))
            batt = _safe(psutil.sensors_battery)
            rx, tx = self._net_rates()
            return {
                "v": SCHEMA_VERSION,
                "sampled_at": datetime.now(UTC).isoformat(),
                "cpu": {
                    "percent": psutil.cpu_percent(None),
                    "load1": _safe(lambda: os.getloadavg()[0]),
                    "cores": psutil.cpu_count(logical=True),
                },
                "memory": {"total": mem.total, "available": mem.available},
                "disk": {"total": disk.total, "free": disk.free} if disk else {},
                "gpus": self._gpus(),
                "network": {"kind": "unknown", "metered": None, "rx_bps": rx, "tx_bps": tx, "rtt_ms": rtt_ms},
                "battery": (
                    {"percent": round(batt.percent, 1), "charging": bool(batt.power_plugged), "power_save": None}
                    if batt is not None
                    else None
                ),
                "thermal": None,
                "pai": self._pai(),
            }
        except Exception:
            logger.debug("sample failed", exc_info=True)
            return None

    # ---- pieces
    def _net_rates(self) -> tuple[float | None, float | None]:
        c = _safe(psutil.net_io_counters)
        if c is None:
            return None, None
        now = time.monotonic()
        last, self._net_last = self._net_last, (now, c.bytes_recv, c.bytes_sent)
        if last is None or now - last[0] < _MIN_NET_SAMPLE_SECONDS:
            return None, None
        dt = now - last[0]
        return max(0.0, (c.bytes_recv - last[1]) / dt), max(0.0, (c.bytes_sent - last[2]) / dt)

    def _pai(self) -> dict[str, Any]:
        cpu = rss = None
        if self._proc is not None:
            try:
                procs = [self._proc, *self._proc.children(recursive=True)]  # plugin subprocesses count as PAI's
                cpu = rss = 0.0
                for p in procs:
                    try:
                        cpu += p.cpu_percent(None)
                        rss += p.memory_info().rss
                    except Exception as exc:  # noqa: BLE001 - one unreadable child process is skipped
                        logger.debug("child process not sampled: %s", exc)
                        continue
            except Exception:  # noqa: BLE001 - a failed process read reports no sample
                cpu = rss = None
        running = None
        if self._tasks is not None:
            running = _safe(self._tasks)
        return {"cpu_percent": cpu, "rss": rss, "tasks_running": running, "tasks_max": None}

    def _gpus(self) -> list[dict[str, Any]]:
        if self._gpu_cmd is None or time.monotonic() < self._gpu_retry_at:
            return []
        try:
            out = subprocess.run(
                [
                    self._gpu_cmd,
                    "--query-gpu=name,utilization.gpu,memory.total,memory.used",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=3,
                check=True,
            ).stdout
        except Exception:  # noqa: BLE001 - a driver hiccup yields no GPU list and a retry later
            self._gpu_retry_at = time.monotonic() + _GPU_RETRY_SECONDS  # driver hiccup: do not ask every beat
            return []
        gpus = []
        for line in out.strip().splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) != _GPU_QUERY_FIELDS:
                continue
            gpus.append(
                {"name": parts[0], "util": _f(parts[1]), "mem_total": _mib(parts[2]), "mem_used": _mib(parts[3])}
            )
        return gpus


def _safe(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 - best-effort probe: failure reads as no value
        return None


def _f(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _mib(text: str) -> int | None:
    v = _f(text)
    return None if v is None else int(v * 1024 * 1024)


def _cpu_model() -> str | None:
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            for line in fh:
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or None
