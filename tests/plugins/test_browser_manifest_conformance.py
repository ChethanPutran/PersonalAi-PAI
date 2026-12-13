"""ISS-0028: every parameter the browser_linux manifest declares is read by the code (camelCase in the manifest,
snake_case inside the plugin used to disagree: book returned missing_required_param, submit never clicked)."""

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

PLUGIN = Path(__file__).resolve().parents[2] / "plugin_registry" / "plugins" / "browser" / "1.0.7" / "linux"
MANIFEST = json.loads((PLUGIN / "manifest.json").read_text())


def load():
    spec = importlib.util.spec_from_file_location("browser_conformance", PLUGIN / "artifact" / "browser_plugin.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def caps():
    return {c["id"]: c["parameters"]["properties"] for c in MANIFEST["capabilities"]}


class Page:
    def __init__(self):
        self.url, self.calls = "https://x.test/", []

    def __getattr__(self, name):
        async def rec(*a, **k):
            self.calls.append((name, a, k))
            if name == "goto":
                return SimpleNamespace(status=200)
            if name in ("title", "inner_text"):
                return "t"

        return rec

    def expect_navigation(self, **k):
        page = self

        class Ctx:
            async def __aenter__(self):
                page.calls.append(("expect_navigation", (), k))

            async def __aexit__(self, *a):
                return False

        return Ctx()


def plugin(page, tmp_path):
    mod = load()
    p = mod.BrowserPlugin({"output_dir": str(tmp_path)})

    class Ctx:
        async def new_page(self):
            return page

        async def close(self):
            pass

    async def ensure():
        p._browser = SimpleNamespace(new_context=lambda **k: _a(Ctx()))

    async def save(ctx, user):
        pass

    p._ensure_browser, p._save_state = ensure, save
    return p


async def _a(v):
    return v


def run(p, cap, params):
    return asyncio.run(p.invoke(cap, params))


def test_navigate_reads_url_and_waitUntil(tmp_path):
    assert set(caps()["browser.navigate"]) == {"url", "waitUntil"}
    page = Page()
    out = run(plugin(page, tmp_path), "browser.navigate", {"url": "https://x.test/", "waitUntil": "networkidle"})
    assert out["ok"] and page.calls[0][2]["wait_until"] == "networkidle"


def test_fillForm_reads_fields_submitSelector_and_screenshot(tmp_path):
    assert set(caps()["browser.fillForm"]) == {"url", "fields", "submitSelector", "screenshot"}
    page = Page()
    out = run(
        plugin(page, tmp_path),
        "browser.fillForm",
        {"url": "https://x.test/", "fields": {"#a": "1"}, "submitSelector": "#go", "screenshot": True},
    )
    names = [c[0] for c in page.calls]
    assert out["ok"] and ("click", ("#go",), {}) in page.calls and "fill" in names and "screenshot" in names
    assert out["submit"]["clicked"] is True


def test_book_reads_startUrl_and_every_step_field_and_action(tmp_path):
    props = caps()["browser.book"]
    assert set(props) == {"startUrl", "steps"}
    step = props["steps"]["items"]["properties"]
    assert set(step) == {"action", "selector", "value", "url", "ms"}
    page = Page()
    steps = [
        {"action": "navigate", "url": "https://y.test/"},
        {"action": "fill", "selector": "#q", "value": "v"},
        {"action": "click", "selector": "#b"},
        {"action": "select", "selector": "#s", "value": "o"},
        {"action": "wait", "ms": 10},
        {"action": "screenshot"},
    ]
    assert {s["action"] for s in steps} == set(step["action"]["enum"])
    out = run(plugin(page, tmp_path), "browser.book", {"startUrl": "https://x.test/", "steps": steps})
    assert out["ok"], out
    seen = [(c[0], c[1]) for c in page.calls]
    assert ("goto", ("https://x.test/",)) in seen and ("goto", ("https://y.test/",)) in seen
    assert ("fill", ("#q", "v")) in seen and ("click", ("#b",)) in seen and ("select_option", ("#s", "o")) in seen
    assert any(n == "screenshot" for n, _ in seen) and out["screenshots"]


def test_wait_ms_is_milliseconds(tmp_path):
    import time

    page = Page()
    t = time.monotonic()
    run(
        plugin(page, tmp_path), "browser.book", {"startUrl": "https://x.test/", "steps": [{"action": "wait", "ms": 50}]}
    )
    assert time.monotonic() - t < 1.0


def test_missing_required_manifest_names_are_reported_by_their_manifest_name(tmp_path):
    out = run(plugin(Page(), tmp_path), "browser.book", {"steps": []})
    assert out["error"] == "missing_required_param" and "startUrl" in out["message"]


def test_snake_case_still_works(tmp_path):
    page = Page()
    assert run(plugin(page, tmp_path), "browser.book", {"start_url": "https://x.test/", "steps": []})["ok"]
