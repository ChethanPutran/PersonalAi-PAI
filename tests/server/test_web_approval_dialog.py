"""The web chat asks for approval with its own dialog (approval-dialog.js), not the browser's confirm()/prompt()."""

import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import home

USER_DIR = Path(home.__file__).parent.parent / "user"


def test_script_is_served_and_public():
    app = FastAPI()
    app.include_router(home.router)
    r = TestClient(app).get("/approval-dialog.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert "PAIDialogs" in r.text and "/confirm" in r.text and "/deny" in r.text
    assert "/approval-dialog.js" in _PUBLIC_PATHS  # the chat page loads it before any token exists


def test_the_dialog_shows_what_the_server_looked_up_before_the_parameters():
    script = (USER_DIR / "approval-dialog.js").read_text(encoding="utf-8")
    assert "(info.facts || []).concat(info.parameters_summary || [])" in script


def test_chat_page_uses_it_and_no_browser_popups():
    html = (USER_DIR / "chat.html").read_text(encoding="utf-8")
    assert '<script src="/approval-dialog.js"></script>' in html
    assert 'ev === "confirm"' in html and "PAIDialogs.approval" in html
    code = re.sub(r"//.*|/\*.*?\*/", "", html, flags=re.S)
    assert not re.search(r"(?<![.\w])(confirm|prompt|alert)\(", code), "use PAIDialogs, not a browser pop-up"


def test_stream_sends_the_confirm_event_only_for_this_chat():
    src = (Path(home.__file__).parent / "chat.py").read_text(encoding="utf-8")
    body = src[
        src.index("async def _on_confirm") : src.index('sub_id = await orchestrator.event_bus.subscribe("chat.status"')
    ]
    assert 'd.get("user_id") != user_id' in body and 'd.get("session_id") != body.session_id' in body
    assert '"parameters"' not in body  # raw parameters never go out, only the masked summary


def test_stream_and_voice_tell_the_page_when_the_prompt_was_answered_elsewhere():
    chat = (Path(home.__file__).parent / "chat.py").read_text(encoding="utf-8")
    assert '"confirm_done"' in chat and "task.confirmation_resolved" in chat
    page = (USER_DIR / "chat.html").read_text(encoding="utf-8")
    assert (
        'ev === "confirm_done"' in page and 'case "approval.requested"' in page and 'case "approval.resolved"' in page
    )


def test_several_steps_that_wait_are_answered_in_one_dialog():
    page = (USER_DIR / "chat.html").read_text(encoding="utf-8")
    assert 'ev === "approval_group"' in page and "PAIDialogs.several" in page
    script = (USER_DIR / "approval-dialog.js").read_text(encoding="utf-8")
    assert '"/approvals/" + encodeURIComponent(group.id)' in script
