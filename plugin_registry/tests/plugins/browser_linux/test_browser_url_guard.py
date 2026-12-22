"""browser 1.0.10 (ISS-0163): only public http(s) addresses open, and the cookie jars are owner-only."""

import asyncio
import importlib.util
import os
import stat
from pathlib import Path

import pytest
from registry_kit import latest_version

PLUGIN = Path(__file__).resolve().parents[3] / "plugins" / "browser" / latest_version("browser") / "linux"


def load():
    spec = importlib.util.spec_from_file_location("browser_url_guard", PLUGIN / "artifact" / "browser_plugin.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://example.com/x",
        "http://localhost:8000/",
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/",
        "http://[::1]/",
        "http://printer.local/",
        "",
        None,
        "http://",
    ],
)
def test_a_non_public_or_non_http_address_is_refused(url):
    out = load().check_url(url)
    assert out["ok"] is False and out["error"] == "url_not_allowed"


@pytest.mark.parametrize("url", ["https://example.com/a?b=1", "http://93.184.216.34/"])
def test_a_public_address_passes(url):
    assert load().check_url(url) is None


def test_private_hosts_can_be_allowed_but_file_never_is():
    mod = load()
    assert mod.check_url("http://localhost:3000", allow_private=True) is None
    assert mod.check_url("file:///etc/passwd", allow_private=True)["error"] == "url_not_allowed"


def test_invoke_refuses_before_any_browser_starts(tmp_path):
    plugin = load().create_plugin({"output_dir": str(tmp_path / "out")})
    for cap, params in (
        ("browser.navigate", {"url": "file:///etc/passwd"}),
        ("browser.fill_form", {"url": "http://localhost/", "fields": {}}),
        ("browser.book", {"start_url": "https://example.com", "steps": [{"action": "navigate", "url": "file:///x"}]}),
    ):
        out = asyncio.run(plugin.invoke(cap, params))
        assert out["error"] == "url_not_allowed", cap
    assert plugin._browser is None


def test_the_jar_folder_is_owner_only_and_the_file_name_cannot_escape(tmp_path):
    plugin = load().create_plugin({"output_dir": str(tmp_path / "out")})
    assert stat.S_IMODE(os.stat(tmp_path / "out").st_mode) == 0o700
    assert plugin._storage_path("../../etc/x").parent == tmp_path / "out"
