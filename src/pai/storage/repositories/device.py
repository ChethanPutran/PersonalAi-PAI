"""Device repository — persistent device metadata."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from pai.observability.tracer import get_tracer
from pai.storage.models import DeviceModel, DevicePresenceEventModel, DeviceResourceSampleModel
from pai.storage.repositories.base import BaseRepository


def _utc_now() -> datetime:
    return datetime.now(UTC)


_PRESENCE = ("online", "offline")


class DeviceRepository(BaseRepository[DeviceModel]):
    """Persists device metadata and last-seen timestamps."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    async def get(self, device_id: str) -> DeviceModel | None:
        """Single-row lookup by device id. Not traced (fast path)."""
        result = await self.session.execute(select(DeviceModel).where(DeviceModel.id == device_id))
        return result.scalar_one_or_none()

    async def list_all(self) -> list[DeviceModel]:
        """Every device in the database.

        Traced — used by `_load_from_db` during startup, where a slow
        query delays the whole server coming online.
        """
        tracer = get_tracer()
        async with tracer.span("device.list_all") as span:
            result = await self.session.execute(select(DeviceModel).order_by(DeviceModel.created_at))
            rows = list(result.scalars().all())
            span.set_attribute("count", len(rows))
            return rows

    async def list_for_user(self, user_id: str) -> list[DeviceModel]:
        """Devices owned by a specific user.

        Traced — CapabilityRouter iterates this on every index rebuild,
        so a slow query directly slows down capability resolution.
        """
        tracer = get_tracer()
        async with tracer.span(
            "device.list_for_user",
            user_id=user_id,
        ) as span:
            result = await self.session.execute(
                select(DeviceModel).where(DeviceModel.user_id == user_id).order_by(DeviceModel.created_at)
            )
            rows = list(result.scalars().all())
            span.set_attribute("count", len(rows))
            span.set_attribute(
                "device_ids",
                [r.id for r in rows],
            )
            return rows

    # ------------------------------------------------------------------
    # Presence history (online/offline transitions)
    # ------------------------------------------------------------------

    def _record_presence(
        self, device_id: str, old: str | None, new: str, reason: str, at: datetime | None = None
    ) -> None:
        """Append a transition event when the device really changed between online and offline."""
        if new not in _PRESENCE or old == new:
            return
        self.session.add(DevicePresenceEventModel(device_id=device_id, status=new, reason=reason, at=at or _utc_now()))

    async def presence_events(
        self,
        device_id: str,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 5000,
    ) -> list[DevicePresenceEventModel]:
        """Transitions of one device inside [since, until], oldest first."""
        stmt = select(DevicePresenceEventModel).where(DevicePresenceEventModel.device_id == device_id)
        if since is not None:
            stmt = stmt.where(DevicePresenceEventModel.at >= since)
        if until is not None:
            stmt = stmt.where(DevicePresenceEventModel.at <= until)
        result = await self.session.execute(
            stmt.order_by(DevicePresenceEventModel.at, DevicePresenceEventModel.id).limit(limit)
        )
        return list(result.scalars().all())

    async def prune_presence_events(self, before: datetime) -> int:
        """Delete transitions older than ``before``, but keep each device's LAST one before it: that event says what state
        the device was in when the kept history starts (without it a device that has been up for months would read as
        "not recorded"). Returns how many rows were deleted."""
        anchors = (
            select(func.max(DevicePresenceEventModel.id))
            .where(DevicePresenceEventModel.at < before)
            .group_by(DevicePresenceEventModel.device_id)
        )
        result = await self.session.execute(
            delete(DevicePresenceEventModel).where(
                DevicePresenceEventModel.at < before, DevicePresenceEventModel.id.notin_(anchors)
            )
        )
        return cast("CursorResult[Any]", result).rowcount or 0

    async def presence_before(self, device_id: str, moment: datetime) -> DevicePresenceEventModel | None:
        """The last transition strictly before ``moment`` (the state the window starts in), or None."""
        result = await self.session.execute(
            select(DevicePresenceEventModel)
            .where(DevicePresenceEventModel.device_id == device_id, DevicePresenceEventModel.at < moment)
            .order_by(DevicePresenceEventModel.at.desc(), DevicePresenceEventModel.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    # ------------------------------------------------------------------
    # Mutations
    # ------------------------------------------------------------------

    async def upsert(
        self,
        device_id: str,
        *,
        name: str = "",
        device_type: str = "unknown",
        platform: str = "unknown",
        platform_version: str = "",
        os_version: str = "",
        architecture: str = "",
        hostname: str = "",
        app_version: str = "",
        runtime_version: str = "",
        status: str = "offline",
        capabilities: list[Any] | None = None,
        metadata: dict[str, Any] | None = None,
        user_id: str | None = None,
        last_seen: datetime | None = None,
    ) -> DeviceModel:
        """Insert or update a device row.

        The update path intentionally only overwrites non-empty fields
        — this lets the mobile app send a partial payload on re-register
        without wiping fields it didn't include. The span's `was_insert`
        attribute tells you which path ran.
        """
        tracer = get_tracer()
        async with tracer.span(
            "device.upsert",
            device_id=device_id,
            user_id=user_id,
            status=status,
        ) as span:
            record = await self.get(device_id)

            if record is None:
                record = DeviceModel(
                    id=device_id,
                    name=name,
                    device_type=device_type,
                    platform=platform,
                    platform_version=platform_version,
                    os_version=os_version,
                    architecture=architecture,
                    hostname=hostname,
                    app_version=app_version,
                    runtime_version=runtime_version,
                    status=status,
                    capabilities=capabilities or [],
                    metadata_json=metadata or {},
                    user_id=user_id,
                    last_seen=last_seen or _utc_now(),
                )
                self.session.add(record)
                await self.session.flush()  # the event row references the device row
                self._record_presence(device_id, None, status, "registered", record.last_seen)
                span.set_attribute("was_insert", True)
            else:
                # Only overwrite non-empty fields so a partial update
                # doesn't wipe existing data.
                if name:
                    record.name = name
                if device_type and device_type != "unknown":
                    record.device_type = device_type
                if platform and platform != "unknown":
                    record.platform = platform
                if platform_version:
                    record.platform_version = platform_version
                if os_version:
                    record.os_version = os_version
                if architecture:
                    record.architecture = architecture
                if hostname:
                    record.hostname = hostname
                if app_version:
                    record.app_version = app_version
                if runtime_version:
                    record.runtime_version = runtime_version
                if status:
                    self._record_presence(device_id, record.status, status, "registered")
                    record.status = status
                if capabilities is not None:
                    record.capabilities = capabilities
                if metadata is not None:
                    record.metadata_json = metadata
                if user_id is not None:
                    record.user_id = user_id
                record.last_seen = last_seen or _utc_now()
                span.set_attribute("was_insert", False)

            await self.session.flush()
            return record

    async def update_status(self, device_id: str, status: str, reason: str = "") -> bool:
        """Set a device's status (online/offline/error) and last_seen.

        Traced because this fires on every connect/disconnect —
        a burst of reconnects hits this hot path repeatedly.
        """
        tracer = get_tracer()
        async with tracer.span(
            "device.update_status",
            device_id=device_id,
            status=status,
        ) as span:
            record = await self.get(device_id)
            if record is None:
                span.set_attribute("found", False)
                return False
            self._record_presence(
                device_id, record.status, status, reason or ("connected" if status == "online" else "disconnected")
            )
            record.status = status
            record.last_seen = _utc_now()
            await self.session.flush()
            span.set_attribute("found", True)
            return True

    async def set_remote_access(
        self,
        device_id: str,
        *,
        install: bool | None = None,
        invoke: bool | None = None,
    ) -> DeviceModel | None:
        """Set the remote-access switches (``None`` = leave as is). Returns the row, or None."""
        record = await self.get(device_id)
        if record is None:
            return None
        if install is not None:
            record.allow_remote_install = bool(install)
        if invoke is not None:
            record.allow_remote_invoke = bool(invoke)
        await self.session.flush()
        return record

    async def set_log_streaming(self, device_id: str, allow: bool) -> DeviceModel | None:
        record = await self.get(device_id)
        if record is None:
            return None
        record.allow_log_streaming = bool(allow)
        await self.session.flush()
        return record

    async def set_terminal_access(self, device_id: str, allow: bool) -> DeviceModel | None:
        record = await self.get(device_id)
        if record is None:
            return None
        record.allow_terminal = bool(allow)
        await self.session.flush()
        return record

    # ------------------------------------------------------------------
    # Resource reporting
    # ------------------------------------------------------------------

    _BUCKET_FIELDS = (
        "samples",
        "cpu_avg",
        "cpu_max",
        "mem_used_pct_avg",
        "mem_used_pct_max",
        "disk_used_pct",
        "gpu_util_avg",
        "gpu_util_max",
        "gpu_mem_used_pct_max",
        "net_rx_bps_avg",
        "net_tx_bps_avg",
        "rtt_ms_avg",
        "battery_min",
        "battery_last",
        "charging",
        "pai_cpu_avg",
        "pai_rss_max",
        "tasks_running_max",
    )

    @staticmethod
    def _bucket_dict(r: DeviceResourceSampleModel) -> dict[str, Any]:
        out = {k: getattr(r, k) for k in DeviceRepository._BUCKET_FIELDS}
        out["bucket_start"] = r.bucket_start if r.bucket_start.tzinfo else r.bucket_start.replace(tzinfo=UTC)
        return out

    async def resource_buckets(self, device_id: str, since: datetime, until: datetime) -> list[dict[str, Any]]:
        result = await self.session.execute(
            select(DeviceResourceSampleModel)
            .where(
                DeviceResourceSampleModel.device_id == device_id,
                DeviceResourceSampleModel.bucket_start >= since,
                DeviceResourceSampleModel.bucket_start <= until,
            )
            .order_by(DeviceResourceSampleModel.bucket_start)
        )
        return [self._bucket_dict(r) for r in result.scalars().all()]

    async def upsert_resource_bucket(
        self, device_id: str, row: dict[str, Any], merge: Callable[..., dict[str, Any]]
    ) -> None:
        """Insert a bucket, or merge into the one already stored for the same start (a restart mid-bucket)."""
        start = row["bucket_start"]
        result = await self.session.execute(
            select(DeviceResourceSampleModel).where(
                DeviceResourceSampleModel.device_id == device_id, DeviceResourceSampleModel.bucket_start == start
            )
        )
        existing = result.scalar_one_or_none()
        if existing is None:
            if await self.get(device_id) is None:  # device deleted meanwhile: nothing to attach it to
                return
            self.session.add(DeviceResourceSampleModel(device_id=device_id, **row))
        else:
            merged = merge(self._bucket_dict(existing), row)
            for k in self._BUCKET_FIELDS:
                setattr(existing, k, merged.get(k))
        await self.session.flush()

    async def prune_resource_samples(self, before: datetime) -> int:
        result = await self.session.execute(
            delete(DeviceResourceSampleModel).where(DeviceResourceSampleModel.bucket_start < before)
        )
        return cast("CursorResult[Any]", result).rowcount or 0

    async def delete_resource_data(self, device_id: str) -> None:
        await self.session.execute(
            delete(DeviceResourceSampleModel).where(DeviceResourceSampleModel.device_id == device_id)
        )
        record = await self.get(device_id)
        if record is not None:
            record.resource_profile = None
        await self.session.flush()

    async def set_resource_profile(self, device_id: str, profile: dict[str, Any]) -> None:
        record = await self.get(device_id)
        if record is not None:
            record.resource_profile = profile
            await self.session.flush()

    async def set_known_folders(self, device_id: str, report: dict[str, Any]) -> bool:
        """Keep what the device reported about its folders (already validated by KnownFoldersReport)."""
        record = await self.get(device_id)
        if record is None:
            return False
        record.known_folders = report
        record.known_folders_reported_at = _utc_now()
        await self.session.flush()
        return True

    async def set_resource_reporting(self, device_id: str, allow: bool) -> DeviceModel | None:
        record = await self.get(device_id)
        if record is None:
            return None
        record.allow_resource_reporting = bool(allow)
        await self.session.flush()
        return record

    async def mark_offline_except(self, connected_ids: list[str]) -> int:
        """Set every stored device that is not in ``connected_ids`` offline (presence is not durable:
        after a restart nothing is online until it connects). Returns how many rows changed."""
        stmt = select(DeviceModel.id).where(DeviceModel.status != "offline")
        if connected_ids:
            stmt = stmt.where(DeviceModel.id.notin_(connected_ids))
        ids = list((await self.session.execute(stmt)).scalars().all())
        if not ids:
            return 0
        now = _utc_now()
        for device_id in ids:
            self._record_presence(device_id, "online", "offline", "backend_restart", now)
        result = await self.session.execute(update(DeviceModel).where(DeviceModel.id.in_(ids)).values(status="offline"))
        return cast("CursorResult[Any]", result).rowcount or 0

    async def touch(self, device_id: str) -> bool:
        """Update last_seen without changing status.

        Traced separately from `update_status` so heartbeat traffic
        doesn't get confused with state transitions in the trace.
        """
        tracer = get_tracer()
        async with tracer.span(
            "device.touch",
            device_id=device_id,
        ) as span:
            record = await self.get(device_id)
            if record is None:
                span.set_attribute("found", False)
                return False
            record.last_seen = _utc_now()
            await self.session.flush()
            span.set_attribute("found", True)
            return True

    async def delete(self, device_id: str) -> bool:
        """Remove a device row. Returns True if a row existed."""
        tracer = get_tracer()
        async with tracer.span(
            "device.delete",
            device_id=device_id,
        ) as span:
            await self.session.execute(  # SQLite does not enforce the cascade by default
                delete(DevicePresenceEventModel).where(DevicePresenceEventModel.device_id == device_id)
            )
            await self.session.execute(
                delete(DeviceResourceSampleModel).where(DeviceResourceSampleModel.device_id == device_id)
            )
            result = await self.session.execute(delete(DeviceModel).where(DeviceModel.id == device_id))
            deleted = cast("CursorResult[Any]", result).rowcount > 0
            span.set_attribute("deleted", deleted)
            return deleted
