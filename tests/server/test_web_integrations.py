"""The web Settings page's Integrations section: its script is served publicly and the page wires it in."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.middleware.auth import _PUBLIC_PATHS
from pai.api.routes import account as account_routes
from pai.api.routes import home as home_routes


def test_the_settings_page_loads_the_section_and_its_script_is_public() -> None:
    app = FastAPI()
    app.include_router(home_routes.router)
    app.include_router(account_routes.router)
    client = TestClient(app)

    script = client.get("/integrations-settings.js")
    assert script.status_code == 200 and "PAIIntegrations" in script.text
    assert "/integrations-settings.js" in _PUBLIC_PATHS, "the page loads it before any token is sent"

    page = client.get("/account/settings").text
    for part in (
        '<script src="/integrations-settings.js"></script>',
        'id="integrations-list"',
        '["integrations", "Integrations", "link"]',
        'PAIIntegrations.mount($("#integrations-list")',
    ):
        assert part in page, part
