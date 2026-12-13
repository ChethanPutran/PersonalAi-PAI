"""A server device has the `files_server` plugin, a desktop has `files`: everything that follows the owner's folder rules
(live logs, watches, transfers, the failure context) must find the settings under whichever one is installed."""

import os

from pai_device.agent.agent import DeviceAgent
from pai_device.config import DeviceConfig
from pai_device.files_plugin import FILES_PLUGIN_IDS, files_plugin_id, files_values
from pai_device.path_policy import ROOTS_ENV, PathPolicy, apply_roots_env


def make_agent(tmp_path):
    return DeviceAgent(
        DeviceConfig(
            backend_url="http://x",
            email="e",
            password="p",
            device_name="d",
            state_dir=tmp_path / "s",
            plugin_dir=tmp_path / "p",
        )
    )


def test_the_lookup_finds_whichever_files_plugin_is_installed():
    assert FILES_PLUGIN_IDS == ("files", "files_server")
    assert files_plugin_id(lambda p: p == "files_server") == "files_server"
    assert files_plugin_id(lambda p: p == "files") == "files"
    assert files_plugin_id(lambda p: False) is None
    configs = {"files_server": {"allowedPaths": ["/data"]}, "browser_linux": {"x": 1}}
    assert files_values(lambda p: p == "files_server", configs) == {"allowedPaths": ["/data"]}
    assert files_values(lambda p: False, configs) is None
    assert files_values(lambda p: p == "files", configs) is None  # installed, nothing saved yet


def test_the_server_plugin_gets_its_folder_bound_from_the_owners_settings(monkeypatch):
    monkeypatch.delenv("PAI_FILES_ROOTS", raising=False)
    assert ROOTS_ENV["files_server"] == "PAI_FILES_ROOTS"
    apply_roots_env("files_server", PathPolicy.from_values({"allowedPaths": ["/data/runs", "/var/log"]}))
    assert os.environ["PAI_FILES_ROOTS"] == "/data/runs;/var/log"
    apply_roots_env("files_server", None)
    assert "PAI_FILES_ROOTS" not in os.environ


def test_the_agent_reads_the_server_plugins_settings_for_logs_watches_and_transfers(tmp_path):
    agent = make_agent(tmp_path)
    agent.plugins.has = lambda pid: pid == "files_server"
    agent.plugin_configs["files_server"] = {
        "allowedPaths": ["/data/runs"],
        "deniedPaths": [],
        "readOnly": False,
        "redactPatterns": [r"ACME-\d+"],
    }
    assert agent._files_installed() is True
    assert agent._files_values()["allowedPaths"] == ["/data/runs"]
    # the watch's failure context follows the same folder rules and redaction patterns
    assert agent.watches._context_refusal("/data/runs/train.log") is None
    assert "outside" in agent.watches._context_refusal("/home/me/other.log")
    assert agent.watches._patterns() == [r"ACME-\d+"]


def test_with_no_files_plugin_nothing_follows_a_folder_rule_so_everything_refuses(tmp_path):
    agent = make_agent(tmp_path)
    agent.plugins.has = lambda pid: False
    assert agent._files_installed() is False and agent._files_values() is None
    assert "Files plugin" in agent.watches._context_refusal("/data/runs/train.log")
