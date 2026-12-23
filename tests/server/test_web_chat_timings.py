"""The web chat's activity feed: what each step does and produced, how long each line took, and the total time.

The page's own ``secs`` and ``stepsBox`` functions are run in Node against a tiny fake DOM (skipped without Node)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from pai.api.routes import home

CHAT = Path(home.__file__).parent.parent / "user" / "chat.html"
NODE = shutil.which("node")

FAKE_DOM = """
class E {
  constructor(tag, cls, text) { this.tag = tag; this.cls = cls || ""; this.children = []; this.dataset = {};
    this._text = text || ""; this.classList = { toggle() {} }; }
  append(...c) { for (const x of c) x.parent = this; this.children.push(...c); }
  after(x) { const sib = this.parent.children; x.parent = this.parent; sib.splice(sib.indexOf(this) + 1, 0, x); }
  remove() {}
  get firstChild() { return this.children[0]; }
  get lastChild() { return this.children[this.children.length - 1]; }
  set textContent(t) { this._text = t; }
  get textContent() { return this._text; }
}
const el = (tag, cls, text) => new E(tag, cls, text);
const toBottom = () => {};
"""

SCENARIO = """
const s = stepsBox();
s.note({ stage: "planning", message: "Understanding your request...", elapsed_ms: 0 });
s.step({ task_id: "t1", capability: "files.list", state: "running", elapsed_ms: 2100 });
s.step({ task_id: "t1", capability: "files.list", state: "completed", duration_ms: 800, elapsed_ms: 2900 });
s.note({ stage: "reply", message: "Writing the reply", elapsed_ms: 2950 });
s.finish({ status: "completed", elapsed_ms: 4200, tasks: [] }, null);
const rows = s.box.children.filter(c => c.cls === "st").map(r => [r.children[1].textContent, r.lastChild.textContent]);
console.log(JSON.stringify({ head: s.box.children[0].children[1].textContent, rows }));
"""


def _page_functions() -> str:
    html = CHAT.read_text(encoding="utf-8")
    return html[html.index("function secs(ms)") : html.index("/* A step of this request needs approval")]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_each_line_shows_its_time_and_the_header_the_total():
    script = FAKE_DOM + _page_functions() + SCENARIO
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    result = json.loads(out)
    assert result["rows"] == [
        ["Understanding your request\u2026", "2.1 s"],  # planning lasted until the first step started
        ["files.list", "0.8 s"],  # no title from the planner: the capability; the step's own server time
        ["Writing the reply", "1.3 s"],  # until the request ended
    ]
    assert result["head"] == "Done \u00b7 1 step \u00b7 4.2 s"


FEED = """
const s = stepsBox();
s.note({ stage: "planning", message: "Understanding your request...", elapsed_ms: 0 });
s.plan({ steps: [
  { task_id: "t1", capability: "files.list", title: "Listing files in Downloads", device_name: "Desk Linux" },
  { task_id: "t2", capability: "files.read", title: "Reading the newest file", device_name: "Desk Linux" } ] });
s.note({ stage: "planned", message: "Plan ready: 2 step(s)", elapsed_ms: 1900 });
s.note({ stage: "executing", message: "Running 2 tool task(s)...", elapsed_ms: 1950 });
const pending = s.box.children.filter(c => c.cls === "st").map(r => [r.children[1].textContent, r.dataset.s]);
s.step({ task_id: "t1", capability: "files.list", title: "Listing files in Downloads", device_name: "Desk Linux",
         state: "running", elapsed_ms: 2000 });
s.step({ task_id: "t1", capability: "files.list", title: "Listing files in Downloads", device_name: "Desk Linux",
         state: "completed", duration_ms: 700, elapsed_ms: 2700, summary: "12 entries" });
s.step({ task_id: "t2", capability: "files.read", title: "Reading the newest file", state: "failed",
         error: "device offline", elapsed_ms: 3000 });
s.finish({ status: "failed", elapsed_ms: 3500, tasks: [] }, null);
const lines = s.box.children.slice(1).map(r => r.cls === "res" ? r.textContent : r.children[1].textContent);
console.log(JSON.stringify({ open: s.box.open, pending, lines, head: s.box.children[0].children[1].textContent }));
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_feed_lists_the_plan_then_says_what_each_step_did_and_produced():
    script = FAKE_DOM + _page_functions() + FEED
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    result = json.loads(out)
    assert result["open"] is True  # visible while it runs, not folded behind a header
    assert result["pending"] == [
        ["Understanding your request\u2026", "run"],
        ["Listing files in Downloads \u00b7 Desk Linux", "wait"],  # known before it runs
        ["Reading the newest file \u00b7 Desk Linux", "wait"],
    ]
    assert result["lines"] == [
        "Understanding your request\u2026",  # "Plan ready" / "Running 2 tool tasks" add no line once steps are listed
        "Listing files in Downloads \u00b7 Desk Linux",
        "\u23bf 12 entries",  # what it produced, under the step
        "Failed: Reading the newest file \u2014 device offline",
    ]
    assert result["head"] == "Failed \u00b7 2 steps \u00b7 3.5 s"


def test_an_older_server_without_times_still_renders():
    """No `elapsed_ms` anywhere (an older backend): no time is shown and nothing breaks."""
    js = _page_functions()
    assert 'typeof ms === "number"' in js and "total !== null" in js


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_reply_links_to_the_services_that_could_be_connected():
    html = CHAT.read_text(encoding="utf-8")
    function = html[html.index("function connectLinks(final)") : html.index("/* ---------- slash commands:")]
    show = """
    const links = connectLinks({ connect: [{ id: "n", name: "<b>Notion", reconnect: false }, { id: "g", name: "GitHub", reconnect: true }] });
    console.log(JSON.stringify([links.map(a => [a.textContent, a.href, a.rel]), connectLinks({}), connectLinks(null)]));
    """
    script = FAKE_DOM + function + show
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    where = "/api/v1/account/settings#integrations"
    assert json.loads(out) == [
        [["Connect <b>Notion", where, "noopener"], ["Connect GitHub again", where, "noopener"]],
        [],
        [],
    ]
