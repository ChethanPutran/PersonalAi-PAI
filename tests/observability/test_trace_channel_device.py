"""Trace summaries carry the request's channel and sending device (ISS-0379), read from the trace.start attributes the
trace already records, and the admin traces list adds the device's name from the registry."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.dependencies import get_current_admin
from pai.api.routes import observability as observability_routes
from pai.observability.events import TraceChannel, TraceEvent, trace_channel
from pai.observability.store import TraceStore


def _start(trace_id: str, name: str, **attributes: Any) -> TraceEvent:
    return TraceEvent(
        trace_id=trace_id,
        span_id="s0",
        parent_span_id=None,
        kind="trace.start",
        name=name,
        timestamp=1.0,
        attributes=attributes,
    )


@pytest.mark.parametrize(
    ("name", "attributes", "channel"),
    [
        ("orchestrator.run", {"origin": "user_direct", "mode": ""}, TraceChannel.CHAT),
        ("orchestrator.run", {"origin": "user_direct", "mode": "voice"}, TraceChannel.VOICE),
        ("orchestrator.run", {"origin": "agent_autonomous"}, TraceChannel.AGENT),
        ("scheduler.run", {"origin": "scheduled"}, TraceChannel.SCHEDULE),
        ("agent.run", {}, TraceChannel.AGENT),
        ("orchestrator.command", {}, TraceChannel.COMMAND),
        ("orchestrator.execute_action", {}, TraceChannel.ACTION),
        ("managed_server.start", {}, TraceChannel.SYSTEM),
        ("something.else", {}, ""),
    ],
)
def test_channel_comes_from_what_the_trace_recorded(name: str, attributes: dict[str, Any], channel: str) -> None:
    assert trace_channel(name, attributes) == channel


def test_summary_keeps_channel_and_sending_device() -> None:
    store = TraceStore(persist_dir=None)
    store.append(_start("t1", "orchestrator.run", origin="user_direct", source_device_id="dev-1", goal="hi"))
    store.append(_start("t2", "orchestrator.execute_action", device_id="dev-2", source_device_id=None))
    store.append(_start("t3", "agent.run"))
    by_id = {s.trace_id: s for s in store.list_traces()}
    assert (by_id["t1"].channel, by_id["t1"].device_id) == ("chat", "dev-1")
    assert (by_id["t2"].channel, by_id["t2"].device_id) == ("action", "dev-2")
    assert (by_id["t3"].channel, by_id["t3"].device_id) == ("agent", "")
    assert by_id["t1"].to_dict()["channel"] == "chat"


class _Registry:
    async def get(self, device_id: str) -> SimpleNamespace | None:
        return SimpleNamespace(name="Desk Linux") if device_id == "dev-1" else None


def test_traces_list_adds_the_device_name(monkeypatch: pytest.MonkeyPatch) -> None:
    store = TraceStore(persist_dir=None)
    store.append(_start("t1", "orchestrator.run", origin="user_direct", source_device_id="dev-1"))
    store.append(_start("t2", "orchestrator.run", origin="user_direct", source_device_id="gone"))
    monkeypatch.setattr(observability_routes, "get_tracer", lambda: SimpleNamespace(store=store))
    app = FastAPI()
    app.include_router(observability_routes.router)
    app.dependency_overrides[get_current_admin] = lambda: SimpleNamespace(id="admin", is_admin=True)
    app.state.context = SimpleNamespace(
        orchestrator=SimpleNamespace(device_manager=SimpleNamespace(registry=_Registry()))
    )
    rows = {r["trace_id"]: r for r in TestClient(app).get("/system/traces").json()["traces"]}
    assert rows["t1"]["device_name"] == "Desk Linux"
    assert rows["t2"]["device_name"] == ""  # a deleted device keeps its id only
    assert rows["t2"]["device_id"] == "gone"
