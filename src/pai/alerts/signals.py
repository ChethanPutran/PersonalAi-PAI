"""Reads the signals one alert check needs from the running server (design PAI-OBS-010).

Every getter reads the CURRENT object from the app context on each check (a settings reload swaps the web search and
maps services), never calls an outside service, and returns ``None`` when its source is missing or fails: that rule is
then skipped for this check and nothing is resolved on its account.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger
from sqlalchemy import select

from pai.alerts.models import (
    CloudServerSignal,
    DatabaseSignal,
    DeviceSignal,
    LLMRouteSignal,
    ProviderSignal,
    ResourceSignal,
    Signals,
    UsageSignal,
)
from pai.devices.models import DeviceStatus
from pai.storage.models import UserModel
from pai_providers import CircuitState

#: provider families with circuits (the ``ServiceProvider`` families, PAI-BIP-010)
PROVIDER_FAMILIES = ("web_search", "maps")


async def _guard(name: str, read: Callable[[], Awaitable[Any]]) -> Any:
    try:
        return await read()
    except Exception as exc:  # noqa: BLE001 - one unreadable signal skips its rule, never the whole check
        logger.debug("alerts: cannot read {}: {}", name, exc)
        return None


class ContextSignals:
    """Reads every signal except request outcomes (the service counts those from the event bus itself)."""

    def __init__(self, context: Any) -> None:
        self._ctx = context

    async def read(self) -> Signals:
        devices = await _guard("devices", self._devices)
        return Signals(
            devices=devices,
            providers=await _guard("providers", self._providers),
            usage=await _guard("usage", self._usage),
            database=await _guard("database", self._database),
            resources=await _guard("resources", lambda: self._resources(devices)),
            cloud_servers=await _guard("cloud servers", self._cloud_servers),
            llm_routes=await _guard("llm routes", self._llm_routes),
        )

    async def _device_infos(self) -> list[Any]:
        registry = self._ctx.orchestrator.device_manager.registry
        return list(await registry.all())

    async def _devices(self) -> list[DeviceSignal]:
        return [
            DeviceSignal(
                id=d.id,
                name=d.name or d.id[:8],
                online=d.status == DeviceStatus.ONLINE,
                last_seen=d.last_seen,
            )
            for d in await self._device_infos()
        ]

    async def _providers(self) -> list[ProviderSignal] | None:
        out: list[ProviderSignal] = []
        seen = False
        for family in PROVIDER_FAMILIES:
            service = getattr(self._ctx, family, None)
            if service is None or not hasattr(service, "readiness"):
                continue
            seen = True
            order = set(service.mode().get("order") or [])
            for r in service.readiness():
                out.append(
                    ProviderSignal(
                        family=family,
                        provider=r.provider,
                        in_use=r.provider in order,
                        circuit_open=r.circuit == CircuitState.OPEN,
                        last_failure=r.last_failure,
                    )
                )
        return out if seen else None

    async def _usage(self) -> list[UsageSignal] | None:
        guard = getattr(self._ctx.orchestrator, "usage_guard", None)
        if guard is None:
            return None
        async with self._ctx.database.sessionmaker() as session:
            users = (await session.execute(select(UserModel.id, UserModel.email))).all()
        out = []
        for uid, email in users:
            status = await guard.status(uid)
            out.append(UsageSignal(user_id=uid, label=email or uid[:8], percent=status.get("percent")))
        return out

    async def _database(self) -> DatabaseSignal:
        h = await self._ctx.database.health()
        return DatabaseSignal(ok=bool(h.get("ok")), latency_ms=h.get("latency_ms"), error=h.get("error"))

    async def _resources(self, devices: list[DeviceSignal] | None) -> list[ResourceSignal] | None:
        service = getattr(self._ctx, "device_resources", None)
        if service is None or devices is None:
            return None
        out = []
        for d in devices:
            latest = service.latest(d.id) if d.online else None
            if not latest or latest.get("stale"):
                continue  # no fresh report: unknown, not "fine" and not "full"
            out.append(
                ResourceSignal(
                    device_id=d.id,
                    name=d.name,
                    disk_pct=(latest.get("disk") or {}).get("used_pct"),
                    memory_pct=(latest.get("memory") or {}).get("used_pct"),
                )
            )
        return out

    async def _cloud_servers(self) -> list[CloudServerSignal] | None:
        service = getattr(self._ctx, "managed_servers", None)
        if service is None:
            return None
        out = []
        for v in await service.list_all():
            usage = v.get("usage") or {}
            out.append(
                CloudServerSignal(
                    id=str(v["id"]),
                    label=str(v.get("name") or v["id"]),
                    used_hours=float(usage.get("used_hours") or 0),
                    limit_hours=usage.get("limit_hours"),
                )
            )
        return out

    async def _llm_routes(self) -> list[LLMRouteSignal] | None:
        router = getattr(getattr(self._ctx.orchestrator, "planner", None), "llm", None)
        health = getattr(router, "route_health", None)
        if router is None or health is None:
            return None
        return [
            LLMRouteSignal(
                route=o.route,
                provider=o.provider,
                model=o.model,
                consecutive_failures=o.consecutive_failures,
                last_error=o.last_error,
            )
            for o in health.snapshot(router.current_routes())  # a route moved to another model is not reported
        ]
