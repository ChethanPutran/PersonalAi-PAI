"""`router.resolve` records WHY a target was chosen and which device/plugin pairs were left out (pai.causal reads it)."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

from pai.devices.models import DeviceStatus
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer, get_tracer, set_tracer
from pai.orchestration import capability_router as cr
from pai.orchestration.capability_router import CapabilityRouter, _DeviceInstall


def _router(monkeypatch):
    plugin = NS(id="files_android", builtin=False, capabilities=["files.write"], version="1.0.0")
    devices = [
        NS(
            id=d,
            status=DeviceStatus.ONLINE,
            name=d,
            device_type="phone",
            platform="android",
            user_id="u1",
            app_version=None,
        )
        for d in ("dev_ok", "dev_denied", "dev_missing")
    ]
    pm = MagicMock()
    pm.get_catalog.return_value = [plugin]
    pm.get_manifest.return_value = NS(capability_names=["files.write"])
    pm.registry.entry_compatibility.return_value = NS(compatible=True, reason="")
    dm = MagicMock()
    dm.list_devices = AsyncMock(return_value=devices)
    r = CapabilityRouter(pm, dm, session_factory=None)
    monkeypatch.setattr(r, "_user_enabled_plugin_ids", AsyncMock(return_value={"files_android"}))
    monkeypatch.setattr(
        r,
        "_device_enabled_plugin_ids",
        AsyncMock(
            return_value={
                "dev_ok": {"files_android": _DeviceInstall("1.0.0")},
                "dev_denied": {"files_android": _DeviceInstall("1.0.0", {"storage": "denied"})},
                "dev_missing": {},
            }
        ),
    )
    monkeypatch.setattr(
        cr,
        "not_allowed_on_device",
        lambda manifest, reported: ["storage"] if reported.get("storage") == "denied" else [],
    )
    monkeypatch.setattr(CapabilityRouter, "_executor_for", staticmethod(lambda p: "device_executor"))
    return r


async def test_resolve_records_candidates_and_why_others_were_rejected(monkeypatch):
    store = TraceStore(persist_dir=None)
    previous = get_tracer()
    set_tracer(Tracer(store))
    try:
        router = _router(monkeypatch)
        with get_tracer().start_trace("t", trace_id="tr"):
            targets = await router.resolve(capability="files.write", user_id="u1")
    finally:
        set_tracer(previous)
    assert [t.device_id for t in targets] == ["dev_ok"]
    span = next(e for e in store.get_trace("tr") if e.name == "router.resolve" and e.kind == "span.end")
    decision = span.attributes["decision"]
    assert [c["device_id"] for c in decision["candidates"]] == ["dev_ok"] and decision["candidates"][0]["rank"] == 1
    rejected = {r["device"]: r["reason"] for r in decision["rejected"]}
    assert "storage" in rejected["dev_denied"] and "not installed" in rejected["dev_missing"]
    assert "dev_ok" not in rejected


async def test_invalidate_drops_rejections(monkeypatch):
    router = _router(monkeypatch)
    await router.resolve(capability="files.write", user_id="u1")
    assert router._rejection_store()["u1"]
    router.invalidate("u1")
    assert "u1" not in router._rejection_store()


async def test_router_built_without_init_still_resolves(monkeypatch):
    """Several tests create the router with __new__ (no __init__); the trace-only store must not break them."""
    r = _router(monkeypatch)
    del r.__dict__["_rejections"]
    assert [t.device_id for t in await r.resolve(capability="files.write", user_id="u1")] == ["dev_ok"]
    r.invalidate()


async def test_an_offline_device_is_recorded_as_left_out_without_changing_routing(monkeypatch):
    router = _router(monkeypatch)
    dm = router.device_manager
    devices = await dm.list_devices("u1")
    devices.append(
        NS(
            id="dev_off",
            status=DeviceStatus.OFFLINE,
            name="Off",
            device_type="phone",
            platform="android",
            user_id="u1",
            app_version=None,
        )
    )
    dm.list_devices = AsyncMock(return_value=devices)
    targets = await router.resolve(capability="files.write", user_id="u1")
    assert [t.device_id for t in targets] == ["dev_ok"]  # routing is unchanged
    rejected = {r["device"]: r["reason"] for r in router._rejection_store()["u1"]["files.write"]}
    assert rejected["dev_off"].startswith("device offline")
