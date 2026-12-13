"""The public landing page served at ``/``: the product message is there and every in-page link goes somewhere."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.routes import home as home_routes


@pytest.fixture(scope="module")
def page() -> str:
    app = FastAPI()
    app.include_router(home_routes.router)
    response = TestClient(app).get("/")
    assert response.status_code == 200
    return response.text


def test_landing_page_leads_with_the_product_message(page: str) -> None:
    assert "<h1>All you need is one.</h1>" in page
    assert "Just ask. PAI makes it happen." in page
    assert "<title>PAI — All you need is one</title>" in page


def test_landing_page_has_the_marketing_sections(page: str) -> None:
    for section in ("what", "how", "devices", "start"):
        assert f'id="{section}"' in page, section
    for outcome in ("Know", "Build", "Control", "Automate"):
        assert f"<h3>{outcome}</h3>" in page, outcome


def test_every_in_page_link_has_a_target(page: str) -> None:
    ids = set(re.findall(r'id="([^"]+)"', page))
    for target in re.findall(r'href="#([^"]+)"', page):
        assert target in ids, f"#{target} points at nothing"


def test_sign_in_and_sign_up_still_work_from_the_page(page: str) -> None:
    for needle in ('id="account"', 'id="submit"', 'id="tab-register"', "/web-device.js"):
        assert needle in page, needle
