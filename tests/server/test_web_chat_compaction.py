"""The web chat shows the summary fold status (PAI-MEM-008 "UI status") from the session detail's counts only."""

import re
from pathlib import Path

from pai.api.routes import home

CHAT = Path(home.__file__).parent.parent / "user" / "chat.html"


def test_chat_page_shows_the_fold_status_in_both_looks():
    html = CHAT.read_text(encoding="utf-8")
    assert "Compacting earlier messages" in html and "Earlier messages summarized" in html
    assert "Couldn't summarize earlier messages; older ones are kept out of context" in html
    assert "compactionUi(d.context)" in html  # shown again after a reload
    assert "watchCompaction(sessionId)" in html  # looked at after each reply (no push channel on the web)
    assert ':root[data-look="quiet"] .cmp-div' in html  # quiet styling; the base rules are the HUD look
    assert "prefers-reduced-motion:reduce){.cmp-spin{animation:none" in html


def test_the_page_never_reads_summary_text():
    html = CHAT.read_text(encoding="utf-8")
    block = html[html.index("function compactionUi") : html.index("/* ---------- sessions ---------- */")]
    assert not re.search(r"\.(text|summary)\b", block)
    assert "innerHTML" not in block  # status text goes in with textContent only
