"""Device resource figures (CPU, memory, GPU, network, battery, PAI's own footprint) reported on the heartbeat.

* ``sanitize_sample`` / ``sanitize_profile`` (pure): the device is untrusted, so every number is checked and clamped and
  unknown stays unknown (``None``), never a made-up 0. The result is advisory data, never used for authorization.
* ``DeviceResourceService``: keeps the LATEST sample per device in memory (what routing and the admin "live" view read),
  averages samples into time buckets (default 5 minutes) and writes one row per bucket, and deletes rows older than the
  retention (default 10 days, ``devices.resource_retention_days``). Raw 20-second samples are never stored.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger

SCHEMA_VERSION = 1
#: Heartbeats come every ~20-30 s; a sample older than this is "unknown", not "current".
STALE_AFTER_SECONDS = 90.0
PRUNE_INTERVAL_SECONDS = 3600
# At most one live ``device.resources`` event per device in this many seconds (heartbeats come every 20 to 30 s; a
# misbehaving device that sends more often must not flood the admin stream).
LIVE_MIN_INTERVAL_SECONDS = 10.0
_MAX_GPUS = 16
_THERMAL = {"none", "light", "moderate", "severe", "critical"}
_NET_KINDS = {"wifi", "cellular", "ethernet", "other", "none", "unknown"}
_TB = 1 << 50  # nothing reports more than a petabyte of RAM or disk


def _num(v: Any, lo: float = 0.0, hi: float = float("inf")) -> float | None:
    """A finite number inside [lo, hi], else None (bool and strings are not numbers here)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    if math.isnan(f) or math.isinf(f) or f < lo or f > hi:
        return None
    return f


def _pct(v: Any) -> float | None:
    return _num(v, 0.0, 100.0)


def _int(v: Any, hi: int = 100_000) -> int | None:
    f = _num(v, 0, hi)
    return None if f is None else int(f)


def _text(v: Any, n: int = 120) -> str | None:
    return v.strip()[:n] or None if isinstance(v, str) else None


def _obj(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _pct_used(total: float | None, free: float | None) -> float | None:
    if not total or free is None or free > total:
        return None
    return round(100.0 * (total - free) / total, 2)


def sanitize_sample(raw: Any) -> dict[str, Any] | None:
    """Validate one sample from a device. Returns the clean dict (same shape as the wire contract, plus derived
    ``used_pct`` values) or None when it is not a usable sample at all."""
    if not isinstance(raw, dict):
        return None
    if raw.get("v") not in (None, SCHEMA_VERSION):
        return None  # a newer layout this server does not know: ignore, do not guess
    cpu, mem, disk, net = _obj(raw.get("cpu")), _obj(raw.get("memory")), _obj(raw.get("disk")), _obj(raw.get("network"))
    pai = _obj(raw.get("pai"))
    m_total, m_avail = _num(mem.get("total"), 0, _TB), _num(mem.get("available"), 0, _TB)
    d_total, d_free = _num(disk.get("total"), 0, _TB), _num(disk.get("free"), 0, _TB)
    gpus = []
    for g in (raw.get("gpus") if isinstance(raw.get("gpus"), list) else [])[:_MAX_GPUS]:
        g = _obj(g)
        total, used = _num(g.get("mem_total"), 0, _TB), _num(g.get("mem_used"), 0, _TB)
        gpus.append(
            {
                "name": _text(g.get("name")),
                "util": _pct(g.get("util")),
                "mem_total": total,
                "mem_used": used,
                "mem_used_pct": _pct_used(total, None if used is None or total is None else total - used),
            }
        )
    batt = raw.get("battery")
    battery = None
    if isinstance(batt, dict) and _pct(batt.get("percent")) is not None:
        battery = {
            "percent": _pct(batt.get("percent")),
            "charging": batt.get("charging") if isinstance(batt.get("charging"), bool) else None,
            "power_save": batt.get("power_save") if isinstance(batt.get("power_save"), bool) else None,
        }
    kind = net.get("kind")
    thermal = raw.get("thermal")
    return {
        "v": SCHEMA_VERSION,
        "cpu": {
            "percent": _pct(cpu.get("percent")),
            "load1": _num(cpu.get("load1"), 0, 100_000),
            "cores": _int(cpu.get("cores"), 4096),
        },
        "memory": {"total": m_total, "available": m_avail, "used_pct": _pct_used(m_total, m_avail)},
        "disk": {"total": d_total, "free": d_free, "used_pct": _pct_used(d_total, d_free)},
        "gpus": gpus,
        "network": {
            "kind": kind if kind in _NET_KINDS else "unknown",
            "metered": net.get("metered") if isinstance(net.get("metered"), bool) else None,
            "rx_bps": _num(net.get("rx_bps"), 0, 1e13),
            "tx_bps": _num(net.get("tx_bps"), 0, 1e13),
            "rtt_ms": _num(net.get("rtt_ms"), 0, 600_000),
        },
        "battery": battery,
        "thermal": thermal if thermal in _THERMAL else None,
        "pai": {
            "cpu_percent": _num(pai.get("cpu_percent"), 0, 100_000),
            "rss": _num(pai.get("rss"), 0, _TB),
            "tasks_running": _int(pai.get("tasks_running")),
            "tasks_max": _int(pai.get("tasks_max")),
        },
    }


def sanitize_profile(raw: Any) -> dict[str, Any] | None:
    """The static hardware description (sent now and then). None when it is not a dict."""
    if not isinstance(raw, dict):
        return None
    gpus = [
        {"name": _text(_obj(g).get("name")), "mem_total": _num(_obj(g).get("mem_total"), 0, _TB)}
        for g in (raw.get("gpus") if isinstance(raw.get("gpus"), list) else [])[:_MAX_GPUS]
    ]
    return {
        "cpu_model": _text(raw.get("cpu_model")),
        "cores": _int(raw.get("cores"), 4096),
        "ram_total": _num(raw.get("ram_total"), 0, _TB),
        "disk_total": _num(raw.get("disk_total"), 0, _TB),
        "gpus": gpus,
        "has_battery": raw.get("has_battery") if isinstance(raw.get("has_battery"), bool) else None,
        "os": _text(raw.get("os")),
    }


# ---------------------------------------------------------------- bucket aggregation


class _Agg:
    __slots__ = ("last", "max", "min", "n", "sum")

    def __init__(self) -> None:
        self.sum = 0.0
        self.n = 0
        self.max: float | None = None
        self.min: float | None = None
        self.last: float | None = None

    def add(self, v: float | None) -> None:
        if v is None:
            return
        self.sum += v
        self.n += 1
        self.last = v
        self.max = v if self.max is None else max(self.max, v)
        self.min = v if self.min is None else min(self.min, v)

    @property
    def avg(self) -> float | None:
        return round(self.sum / self.n, 2) if self.n else None


@dataclass
class _Bucket:
    start: datetime
    samples: int = 0
    a: dict[str, _Agg] = field(default_factory=dict)
    charging: bool | None = None
    tasks_running_max: int | None = None

    def agg(self, name: str) -> _Agg:
        return self.a.setdefault(name, _Agg())

    def add(self, s: dict[str, Any]) -> None:
        self.samples += 1
        gpu_util = [g["util"] for g in s["gpus"] if g["util"] is not None]
        gpu_mem = [g["mem_used_pct"] for g in s["gpus"] if g["mem_used_pct"] is not None]
        for name, v in (
            ("cpu", s["cpu"]["percent"]),
            ("mem", s["memory"]["used_pct"]),
            ("disk", s["disk"]["used_pct"]),
            ("gpu", max(gpu_util) if gpu_util else None),
            ("gpu_mem", max(gpu_mem) if gpu_mem else None),
            ("rx", s["network"]["rx_bps"]),
            ("tx", s["network"]["tx_bps"]),
            ("rtt", s["network"]["rtt_ms"]),
            ("batt", s["battery"]["percent"] if s["battery"] else None),
            ("pai_cpu", s["pai"]["cpu_percent"]),
            ("pai_rss", s["pai"]["rss"]),
        ):
            self.agg(name).add(v)
        if s["battery"] and s["battery"]["charging"] is not None:
            self.charging = s["battery"]["charging"]
        t = s["pai"]["tasks_running"]
        if t is not None:
            self.tasks_running_max = t if self.tasks_running_max is None else max(self.tasks_running_max, t)

    def row(self) -> dict[str, Any]:
        g = self.agg
        return {
            "bucket_start": self.start,
            "samples": self.samples,
            "cpu_avg": g("cpu").avg,
            "cpu_max": g("cpu").max,
            "mem_used_pct_avg": g("mem").avg,
            "mem_used_pct_max": g("mem").max,
            "disk_used_pct": g("disk").last,
            "gpu_util_avg": g("gpu").avg,
            "gpu_util_max": g("gpu").max,
            "gpu_mem_used_pct_max": g("gpu_mem").max,
            "net_rx_bps_avg": g("rx").avg,
            "net_tx_bps_avg": g("tx").avg,
            "rtt_ms_avg": g("rtt").avg,
            "battery_min": g("batt").min,
            "battery_last": g("batt").last,
            "charging": self.charging,
            "pai_cpu_avg": g("pai_cpu").avg,
            "pai_rss_max": g("pai_rss").max,
            "tasks_running_max": self.tasks_running_max,
        }


def merge_rows(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Combine two partial rows of the SAME bucket (the backend restarted mid-bucket): sample-weighted averages,
    max of maxima, min of minima, the newer 'last' values."""
    n0, n1 = old["samples"] or 0, new["samples"] or 0
    out = dict(new)
    out["samples"] = n0 + n1
    for k in new:
        if k in ("bucket_start", "samples"):
            continue
        a, b = old.get(k), new.get(k)
        if a is None or b is None:
            out[k] = b if b is not None else a
        elif k.endswith("_avg"):
            out[k] = round((a * n0 + b * n1) / (n0 + n1), 2) if n0 + n1 else b
        elif k.endswith("_max"):
            out[k] = max(a, b)
        elif k == "battery_min":
            out[k] = min(a, b)
        else:
            out[k] = b
    return out


# ---------------------------------------------------------------- the service


class DeviceResourceService:
    def __init__(
        self,
        session_factory: Any,
        *,
        bucket_seconds: int = 300,
        retention_days: float = 10.0,
        clock: Callable[[], float] = time.time,
        event_bus: Any | None = None,
        live_min_interval: float = LIVE_MIN_INTERVAL_SECONDS,
    ) -> None:
        self._sf = session_factory
        # Publishes the newest figures as ``device.resources`` for the admin live view (only the admin stream subscribes
        # to ``device.*`` figures; user streams listen to task/dag events only).
        self._bus = event_bus
        self._live_min_interval = float(live_min_interval)
        self._last_live: dict[str, float] = {}
        self.bucket_seconds = int(bucket_seconds)
        self.retention_days = float(retention_days)
        self._clock = clock
        self._latest: dict[str, dict[str, Any]] = {}
        self._open: dict[str, _Bucket] = {}
        self._profile_sent: dict[str, dict[str, Any]] = {}
        self._task: asyncio.Task[Any] | None = None
        self._stop = asyncio.Event()

    # ---- lifecycle
    async def start(self) -> None:
        await self.prune()
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="device-resources")

    async def shutdown(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001 - shutdown: the loop's end state is irrelevant
                logger.debug("device resource loop ended with {!r}", exc)
            self._task = None
        await self.flush_all()

    async def _loop(self) -> None:
        last_prune = self._clock()
        while not self._stop.is_set():
            await asyncio.sleep(min(60.0, self.bucket_seconds))
            try:
                await self.flush_due()  # a device that went quiet must not keep its bucket forever
                if self._clock() - last_prune >= PRUNE_INTERVAL_SECONDS:
                    await self.prune()
                    last_prune = self._clock()
            except Exception:  # noqa: BLE001 - the maintenance loop must survive any failure
                logger.exception("device resource maintenance failed")

    # ---- ingest / reads
    def _bucket_start(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts - (ts % self.bucket_seconds), tz=UTC)

    async def ingest(self, device_id: str, raw_sample: Any, raw_profile: Any = None) -> bool:
        """Take one heartbeat's figures. Returns False when the sample was unusable (ignored)."""
        profile = sanitize_profile(raw_profile) if raw_profile is not None else None
        if profile is not None and self._profile_sent.get(device_id) != profile:
            self._profile_sent[device_id] = profile
            await self._store_profile(device_id, profile)
        sample = sanitize_sample(raw_sample)
        if sample is None:
            return False
        now = self._clock()
        sample["received_at"] = datetime.fromtimestamp(now, tz=UTC).isoformat()
        self._latest[device_id] = sample
        start = self._bucket_start(now)
        cur = self._open.get(device_id)
        if cur is not None and cur.start != start:
            await self._flush(device_id)
            cur = None
        if cur is None:
            cur = self._open[device_id] = _Bucket(start=start)
        cur.add(sample)
        await self._publish_live(device_id, now)
        return True

    async def _publish_live(self, device_id: str, now: float) -> None:
        """Push the sample just stored to the admin live view, at most once per ``live_min_interval`` per device. It
        carries only figures the device already reported (the ``latest`` view)."""
        if self._bus is None:
            return
        last = self._last_live.get(device_id)
        if last is not None and now - last < self._live_min_interval:
            return
        self._last_live[device_id] = now
        from pai.event_bus.events import EventType

        # publish() only queues the event locally (a NATS failure is logged inside the bus), so nothing to catch here.
        await self._bus.publish(
            EventType.DEVICE_RESOURCES,
            {"device_id": device_id, "latest": self.latest(device_id)},
            source="device_resources",
        )

    def latest(self, device_id: str) -> dict[str, Any] | None:
        """The newest sample with its age; ``stale`` when no heartbeat brought one recently (treat as unknown)."""
        s = self._latest.get(device_id)
        if s is None:
            return None
        age = max(0.0, self._clock() - datetime.fromisoformat(s["received_at"]).timestamp())
        return {**s, "age_seconds": round(age, 1), "stale": age > STALE_AFTER_SECONDS}

    async def history(self, device_id: str, since: datetime, until: datetime) -> list[dict[str, Any]]:
        from pai.storage.repositories.device import DeviceRepository

        async with self._sf() as session:
            rows = await DeviceRepository(session).resource_buckets(device_id, since, until)
        out = [r for r in rows]
        cur = self._open.get(device_id)
        if cur is not None and since <= cur.start <= until:  # the bucket still filling
            row = cur.row()
            same = next((i for i, r in enumerate(out) if r["bucket_start"] == cur.start), None)
            if same is None:
                out.append(row)
            else:
                out[same] = merge_rows(out[same], row)
        return out

    # ---- writes
    async def _store_profile(self, device_id: str, profile: dict[str, Any]) -> None:
        from pai.storage.repositories.device import DeviceRepository

        try:
            async with self._sf() as session:
                await DeviceRepository(session).set_resource_profile(device_id, profile)
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - best-effort persistence
            logger.debug("could not store resource profile of {}: {}", device_id, exc)

    async def _flush(self, device_id: str) -> None:
        bucket = self._open.pop(device_id, None)  # popped first: a concurrent ingest starts a fresh bucket
        if bucket is None or not bucket.samples:
            return
        from pai.storage.repositories.device import DeviceRepository

        try:
            async with self._sf() as session:
                await DeviceRepository(session).upsert_resource_bucket(device_id, bucket.row(), merge_rows)
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - best-effort persistence
            logger.warning("could not store resource bucket of {}: {}", device_id, exc)

    async def flush_due(self) -> None:
        now_start = self._bucket_start(self._clock())
        for device_id in [d for d, b in self._open.items() if b.start < now_start]:
            await self._flush(device_id)

    async def flush_all(self) -> None:
        for device_id in list(self._open):
            await self._flush(device_id)

    async def forget(self, device_id: str, *, delete_stored: bool = False) -> None:
        """Drop what is held for a device (sharing switched off, device deleted). ``delete_stored`` also deletes the
        saved history."""
        self._latest.pop(device_id, None)
        self._open.pop(device_id, None)
        self._profile_sent.pop(device_id, None)
        self._last_live.pop(device_id, None)
        if delete_stored:
            from pai.storage.repositories.device import DeviceRepository

            async with self._sf() as session:
                await DeviceRepository(session).delete_resource_data(device_id)
                await session.commit()

    async def prune(self) -> int:
        from pai.storage.repositories.device import DeviceRepository

        cutoff = datetime.fromtimestamp(self._clock(), tz=UTC) - timedelta(days=self.retention_days)
        try:
            async with self._sf() as session:
                n = await DeviceRepository(session).prune_resource_samples(cutoff)
                await session.commit()
            if n:
                logger.info("Pruned {} device resource rows older than {} days", n, self.retention_days)
            return n
        except Exception as exc:  # noqa: BLE001 - pruning is best-effort
            logger.warning("device resource pruning failed: {}", exc)
            return 0
