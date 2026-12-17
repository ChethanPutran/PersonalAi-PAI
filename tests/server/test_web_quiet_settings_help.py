"""The user Settings and Help pages in the quiet look (PAI-FE-011 phase 7b, boards WebSettings / WebHelp).

The quiet look adds a site top bar, a page title, coloured tiles, a help search and the "Good to know" notes as
questions; the HUD look must keep every element it had. These tests read the served pages and check both: the
quiet parts are there, scoped to the quiet look, and the HUD parts and the ids the page script relies on are kept.
"""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.routes import account as account_routes
from pai.common.constants import API_PREFIX

USER_DIR = Path(__file__).resolve().parents[2] / "src/pai/api/user"

# Ids the settings page script reads (profile, usage, cloud server, sign-out): renaming one breaks the page.
SETTINGS_IDS = (
    "app",
    "nav",
    "side-avatar",
    "side-name",
    "side-email",
    "signout",
    "p-avatar",
    "p-title",
    "p-since",
    "p-name",
    "p-email",
    "p-tz",
    "p-locale",
    "p-save",
    "usage-card",
    "u-chip",
    "u-bar",
    "u-fill",
    "u-text",
    "u-reset",
    "cloud-server",
    "devices-list",
)


def _page(path: str, look: str) -> str:
    app = FastAPI()
    app.include_router(account_routes.router, prefix=API_PREFIX)
    app.state.context = SimpleNamespace(running_settings={"appearance": {"look": look}})
    response = TestClient(app).get(f"{API_PREFIX}/account/{path}")
    assert response.status_code == 200
    assert f'data-look="{look}"' in response.text
    return response.text


@pytest.mark.parametrize("look", ["quiet", "hud"])
def test_settings_page_keeps_every_scripted_id_and_adds_the_quiet_top_bar(look: str) -> None:
    page = _page("settings", look)
    for element_id in SETTINGS_IDS:
        assert f'id="{element_id}"' in page, element_id
    assert 'class="qnav q-only"' in page and 'class="q-head"' in page
    assert 'href="/api/v1/account/settings" aria-current="page"' in page and 'id="qacct-out"' in page
    # The HUD keeps its own header, sidebar foot and "Back to chat": the quiet look only hides them.
    for hud_part in ('class="side-foot"', 'class="side-help"', "back-chat", 'class="page-title"'):
        assert hud_part in page


def test_settings_quiet_rules_are_scoped_to_the_quiet_look() -> None:
    page = (USER_DIR / "settings.html").read_text(encoding="utf-8")
    quiet_css = page.split("/* ---------- quiet look (PAI-FE-011 phase 7b", 1)[1].split("</style>", 1)[0]
    quiet_css = re.sub(r"/\*.*?\*/", "", quiet_css.split("*/", 1)[1], flags=re.S)
    selectors = [s.strip() for s in re.findall(r"^\s*([^{}@/][^{}]*)\{", quiet_css, re.M)]
    loose = [s for s in selectors if not s.startswith(':root[data-look="quiet"]') and not s.startswith(".q-")]
    assert loose == []
    assert 'QUIET ? "%" : "% used"' in page  # the HUD keeps its "42% used" chip


def test_help_page_has_tiles_search_questions_and_keeps_the_hud_notes() -> None:
    page = _page("help", "quiet")
    cards = re.findall(r'<section class="card"><div class="hd"><span class="ic"', page)
    assert len(cards) == 11
    assert 'id="q-search"' in page and 'href="settings#plugins"' in page
    faq = re.findall(r"<details(?: open)?><summary>([^<]+)<", page)
    assert len(faq) == 6 and faq[0] == "Why does PAI ask before some actions?"
    # Every "Good to know" note (HUD) is answered by a question (quiet), so neither look loses information.
    note = page.split('<div class="note hud-only">', 1)[1].split("</div>", 1)[0]
    answers = " ".join(re.findall(r"</summary><p>([^<]+)</p>", page))
    for line in re.findall(r"<li>([^<]+)</li>", note)[:3]:
        assert line in answers, line
    assert page.count("hud-only") >= 5  # the agent guide card and the note stay for the HUD look


def test_help_page_reads_no_user_data_on_the_server() -> None:
    page = _page("help", "hud")
    assert 'id="qacct-t">Your account</span>' in page and 'id="qacct-who"></div>' in page  # filled in the browser


def test_site_css_styles_one_site_header_only_in_the_quiet_look() -> None:
    css = (USER_DIR / "site.css").read_text(encoding="utf-8")
    # The two old headers (.q-top for settings/help, the .qnav pill for home/chat) are one now (ISS-0379).
    assert ".q-top" not in css and ".q-acct" not in css
    assert css.count('\n:root[data-look="quiet"] .qnav {') == 1  # one rule set, plus its phone size
    assert ".q-only { display: none !important; }" in css  # hidden in the HUD look
