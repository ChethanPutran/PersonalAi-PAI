from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer
from pai.orchestration.state_snapshot import capture_state_snapshot
from pai.causal import NodeKind, build_graph


async def test_snapshot_reports_devices_switches_and_prompt_versions():
    dm = MagicMock()
    dm.list_devices = AsyncMock(return_value=[
        NS(id="a", name="Phone", status="online", platform="android", app_version="1.2.0",
           allow_remote_install=False, allow_remote_invoke=True),
        NS(id="b", name="Box", status="offline"),                     # carries no switches: unknown, not guessed
    ])
    reg = MagicMock()
    reg.current_version.side_effect = lambda pid: {"planning.goal_decomposition": "1.0.0"}[pid]
    snap = await capture_state_snapshot(device_manager=dm, user_id="u1", source_device_id="a", prompt_registry=reg)
    assert snap["source_device_id"] == "a" and snap["runtime_version"]
    a, b = snap["devices"]
    assert (a["allow_remote_invoke"], a["allow_remote_install"]) == (True, False)
    assert b["allow_remote_invoke"] is None and b["status"] == "offline"
    assert snap["prompts"] == {"planning.goal_decomposition": "1.0.0", "chat.reply": None}


async def test_snapshot_never_raises():
    dm = MagicMock()
    dm.list_devices = AsyncMock(side_effect=RuntimeError("db down"))
    snap = await capture_state_snapshot(device_manager=dm, user_id="u1")
    assert "db down" in snap["devices_error"] and snap["prompts"] == {}
    assert (await capture_state_snapshot(device_manager=None, user_id="u1"))["devices"] == []


async def test_causal_graph_shows_the_snapshot_as_a_state_node():
    store = TraceStore(persist_dir=None)
    tracer = Tracer(store)
    with tracer.start_trace("chat", trace_id="t"):
        with tracer.span("state.snapshot") as sp:
            sp.set_attribute("snapshot", {"devices": []})
    g = build_graph(store.get_trace("t"))
    state = [n for n in g.nodes if n.kind == NodeKind.STATE]
    assert len(state) == 1 and state[0].attributes["snapshot"] == {"devices": []}
