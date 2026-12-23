"""Skills on the web pages: both scripts are served publicly and the Settings and chat pages wire them in."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import account as account_routes
from pai.api.routes import home as home_routes


def test_the_pages_load_their_skill_scripts() -> None:
    app = FastAPI()
    app.include_router(home_routes.router)
    app.include_router(account_routes.router)
    client = TestClient(app)

    settings, chat = client.get("/account/settings").text, client.get("/chat").text
    for script, name, page in (("/skills-settings.js", "PAISkills", settings), ("/skill-run.js", "PAISkillRun", chat)):
        served = client.get(script)
        assert served.status_code == 200 and name in served.text
        assert script in _PUBLIC_PATHS, "the page loads it before any token is sent"
        assert f'<script src="{script}"></script>' in page
    for part in ('["skills", "Skills", ', 'PAISkills.mount($("#skills-list")', 'id="skills-list"'):
        assert part in settings, part
    for part in ('ev === "skill.run"', 'ev === "skill.step"', 'ev === "skill.waiting"', '"pai.chat.send"'):
        assert part in chat, part
