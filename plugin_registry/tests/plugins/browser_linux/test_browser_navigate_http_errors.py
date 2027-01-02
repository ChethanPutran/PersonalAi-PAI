"""browser.navigate 1.0.6: a page the site refused is a failure, not content to summarize (trace b7727e5c: Google's
HTTP 429 'unusual traffic' page was returned as ok:true and then summarized)."""

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from registry_kit import latest_version

REGISTRY = Path(__file__).resolve().parents[3] / "plugins" / "browser"
PLUGIN = REGISTRY / latest_version("browser") / "linux"  # the newest keeps the fix


def load():
    spec = importlib.util.spec_from_file_location("browser_under_test", PLUGIN / "artifact" / "browser_plugin.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("status", [None, 200, 204, 301, 399])
def test_a_page_that_loaded_is_not_a_failure(status):
    assert load().http_failure(status, "https://x.y", "t") is None


@pytest.mark.parametrize(
    "status,code,retryable",
    [
        (429, "rate_limited", False),
        (403, "access_denied", False),
        (401, "access_denied", False),
        (404, "page_not_found", False),
        (410, "page_not_found", False),
        (500, "site_error", True),
        (503, "site_error", True),
        (418, "http_error", False),
    ],
)
def test_a_refused_page_fails_with_a_code_a_message_and_whether_to_retry(status, code, retryable):
    out = load().http_failure(status, "https://www.google.com/sorry/index", "blocked")
    assert out["ok"] is False and out["error"] == code and out["status"] == status and out["retryable"] is retryable
    assert "text" not in out  # the block page is not handed on as content


def test_the_device_contract_keeps_the_failure_and_the_backend_reads_it_as_one():
    from pai_device.plugins import contract_result  # the adapter every Python plugin goes through

    out = contract_result(load().http_failure(429, "https://g.co/sorry", "t"))
    assert out["ok"] is False and out["error"] == "rate_limited" and out["retryable"] is False


class _Page:
    def __init__(self, status):
        self.url, self._status = "https://news.example/x", status

    async def goto(self, *a, **k):
        return SimpleNamespace(status=self._status)

    async def title(self):
        return "title"

    async def inner_text(self, sel):
        return "Our systems have detected unusual traffic"


class _Ctx:
    def __init__(self, status):
        self._status = status

    async def new_page(self):
        return _Page(self._status)

    async def close(self):
        pass


def _plugin(mod, status):
    p = mod.BrowserPlugin({"output_dir": "/tmp/pai-browser-test"})

    async def ensure():
        p._browser = SimpleNamespace(new_context=lambda **k: _async(_Ctx(status)))

    async def save(ctx, user):
        pass

    p._ensure_browser, p._save_state = ensure, save
    return p


async def _async(x):
    return x


def test_navigate_returns_the_failure_for_429_and_the_page_for_200():
    mod = load()
    bad = asyncio.run(_plugin(mod, 429).invoke("browser.navigate", {"url": "https://news.example/x"}))
    assert bad["ok"] is False and bad["error"] == "rate_limited" and "text" not in bad
    good = asyncio.run(_plugin(mod, 200).invoke("browser.navigate", {"url": "https://news.example/x"}))
    assert good["ok"] is True and good["status"] == 200 and good["text"].startswith("Our systems")


@pytest.mark.parametrize(("length", "cut"), [(20_000, False), (20_001, True)])
def test_a_long_page_says_that_its_text_was_cut(monkeypatch, length, cut):
    """1.0.11: the first 20000 characters are returned, for navigate, fill_form and book alike."""

    async def long_text(self, sel):
        return "a" * length

    monkeypatch.setattr(_Page, "inner_text", long_text)
    plugin = _plugin(load(), 200)
    for capability, params in (
        ("browser.navigate", {"url": "https://news.example/x"}),
        ("browser.fill_form", {"url": "https://news.example/x", "fields": {}}),
        ("browser.book", {"start_url": "https://news.example/x", "steps": []}),
    ):
        out = asyncio.run(plugin.invoke(capability, params))
        assert out["ok"] is True and out["truncated"] is cut and len(out["text"]) == 20_000, capability


def _is_pruned(version: str) -> bool:
    """A released version is immutable; once pruned it is gone from plugins/ and recorded in prune.json."""
    pruned = json.loads((REGISTRY.parents[1] / "prune.json").read_text())["pruned"]
    return any(e["folder"] == "browser" and e["version"] == version for e in pruned)


def test_the_new_version_is_declared_with_a_changelog_and_the_old_one_is_untouched():
    new_dir = REGISTRY / "1.0.6" / "linux"
    if new_dir.exists():
        m = json.loads((new_dir / "manifest.json").read_text())
        assert m["version"] == "1.0.6" and m["changelog"]["summary"] and m["changelog"]["fixes"]
    else:
        assert _is_pruned("1.0.6")
    old_dir = REGISTRY / "1.0.5" / "linux"
    if old_dir.exists():
        assert json.loads((old_dir / "manifest.json").read_text())["version"] == "1.0.5"
        assert "http_failure" not in (old_dir / "artifact" / "browser_plugin.py").read_text()
    else:
        assert _is_pruned("1.0.5")
