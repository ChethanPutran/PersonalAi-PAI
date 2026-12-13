from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

from pai.causal import NodeKind, build_graph
from pai.observability.store import TraceStore
from pai.observability.tracer import Tracer
from pai.orchestration.state_snapshot import capture_state_snapshot


async def test_snapshot_reports_devices_switches_and_prompt_versions():
    dm = MagicMock()
    dm.list_devices = AsyncMock(
        return_value=[
            NS(
                id="a",
                name="Phone",
                status="online",
                platform="android",
                app_version="1.2.0",
                allow_remote_install=False,
                allow_remote_invoke=True,
            ),
            NS(id="b", name="Box", status="offline"),  # carries no switches: unknown, not guessed
        ]
    )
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


class PM:
    def __init__(self, by_device, fail=()):
        self.by_device, self.fail, self.asked = by_device, set(fail), []

    async def list_device_plugins(self, device_id):
        self.asked.append(device_id)
        if device_id in self.fail:
            raise RuntimeError("db down")
        return self.by_device.get(device_id, [])


def _dm():
    dm = MagicMock()
    dm.list_devices = AsyncMock(
        return_value=[NS(id="a", name="Phone", status="online"), NS(id="b", name="Box", status="online")]
    )
    return dm


async def test_snapshot_lists_installed_plugins_with_version_enabled_and_permissions():
    pm = PM(
        {
            "a": [
                {
                    "plugin_id": "camera",
                    "version": "1.0.3",
                    "is_installed": True,
                    "enabled_on_device": True,
                    "permissions": {"camera": "granted", "mic": "denied"},
                },
                {"plugin_id": "files", "version": "1.1.0", "is_installed": False, "enabled_on_device": False},
            ]
        }
    )
    snap = await capture_state_snapshot(device_manager=_dm(), user_id="u1", plugin_manager=pm)
    a, b = snap["devices"]
    assert a["plugins"] == {
        "camera": {"version": "1.0.3", "enabled": True, "permissions": {"camera": "granted", "mic": "denied"}}
    }
    assert b["plugins"] == {}  # nothing installed: recorded as empty, not unknown


async def test_a_plain_chat_turn_and_a_failing_read_leave_plugins_out_without_failing():
    pm = PM({}, fail=["a"])
    skipped = await capture_state_snapshot(device_manager=_dm(), user_id="u1", plugin_manager=pm, include_plugins=False)
    assert pm.asked == [] and all("plugins" not in d for d in skipped["devices"])
    snap = await capture_state_snapshot(device_manager=_dm(), user_id="u1", plugin_manager=pm)
    a, b = snap["devices"]
    assert "plugins" not in a and b["plugins"] == {}  # unknown for the one that failed


def test_compare_reports_plugin_updates_switches_and_permissions():
    from pai.causal.compare import _state_changes

    def dev(plugins):
        return {"devices": [{"id": "a", "name": "Phone", "plugins": plugins}]}

    good = dev(
        {
            "camera": {"version": "1.0.2", "enabled": True, "permissions": {"camera": "granted"}},
            "files": {"version": "1.1.0", "enabled": True, "permissions": {}},
        }
    )
    bad = dev(
        {
            "camera": {"version": "1.0.3", "enabled": False, "permissions": {"camera": "denied"}},
            "shell": {"version": "1.0.0", "enabled": True, "permissions": {}},
        }
    )
    names = {c.subject: (c.before, c.after) for c in _state_changes(good, bad)}
    assert names["plugin camera on Phone: version"] == ("1.0.2", "1.0.3")
    assert names["plugin camera on Phone: enabled"] == (True, False)
    assert names["plugin camera on Phone: permission camera"] == ("granted", "denied")
    assert names["plugin files on Phone"] == ("installed", "absent") and names["plugin shell on Phone"] == (
        "absent",
        "installed",
    )


def test_compare_ignores_plugins_when_one_run_did_not_record_them():
    from pai.causal.compare import _state_changes

    with_p = {"devices": [{"id": "a", "name": "Phone", "plugins": {"camera": {"version": "1"}}}]}
    without = {"devices": [{"id": "a", "name": "Phone"}]}
    assert _state_changes(with_p, without) == [] and _state_changes(without, with_p) == []
