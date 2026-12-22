"""A plugin whose saved folder settings are unreadable must not run file calls on defaults (ISS-0039)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from pai_device.agent.agent import DeviceAgent
from pai_device.path_policy import unreadable_settings_refusal
from pai_device.plugin_config_store import PluginConfigStore


def test_helper_refuses_only_a_folder_plugin_with_unreadable_settings() -> None:
    assert unreadable_settings_refusal("files_server", ["files_server"]) is not None
    assert unreadable_settings_refusal("files_server", []) is None
    assert unreadable_settings_refusal("notes_other", ["notes_other"]) is None


def test_corrupt_settings_file_pauses_file_calls_until_it_is_replaced(tmp_path) -> None:
    store = PluginConfigStore(tmp_path)
    store.save("files_server", {"deniedPaths": ["/data/secret"], "readOnly": True})
    (tmp_path / "files_server.json").write_text("{not json")
    assert store.load_all() == {}
    assert store.problems == ["files_server"]

    plugin = SimpleNamespace(id="files_server")
    fake = SimpleNamespace(
        plugins=SimpleNamespace(find_by_capability=lambda _c: plugin),
        plugin_configs={},
        config_store=store,
    )
    refusal = DeviceAgent._enforce_plugin_config(cast(Any, fake), "files.read", {"path": "/data/secret/x"})
    assert refusal is not None and "paused" in refusal

    store.problems.remove("files_server")  # the server copy was fetched
    assert DeviceAgent._enforce_plugin_config(cast(Any, fake), "files.read", {"path": "/data/secret/x"}) is None
