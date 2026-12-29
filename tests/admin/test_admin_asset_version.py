"""Admin files get a new address with every update, so no cache can hand out old ones (ISS-0463)."""

import os
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pai.api.admin.static_app import ADMIN_STATIC_DIR, AdminStaticFiles, asset_version, version_assets


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.mount("/admin/static", AdminStaticFiles(directory=str(ADMIN_STATIC_DIR)), name="admin-static")
    return TestClient(app)


def test_the_version_changes_when_a_file_does_and_only_then(tmp_path: Path) -> None:
    file = tmp_path / "js" / "a.js"
    file.parent.mkdir()
    file.write_text("one")
    before = asset_version(tmp_path)
    assert asset_version(tmp_path) == before and re.fullmatch(r"[0-9a-f]{12}", before)
    os.utime(file, ns=(1, 1))
    assert asset_version(tmp_path) != before


@pytest.mark.parametrize("page", ["index.html", "terminal.html"])
def test_every_file_a_page_loads_has_the_version_and_is_the_real_file(client: TestClient, page: str) -> None:
    html = version_assets((ADMIN_STATIC_DIR / page).read_text(encoding="utf-8"), asset_version())
    links = re.findall(r'(?:src|href)="(/admin/static/[^"]+)"', html)
    assert links
    for link in links:
        assert link.startswith(f"/admin/static/v/{asset_version()}/"), link
        real = ADMIN_STATIC_DIR / link.split("/", 5)[5]
        assert client.get(link).content == real.read_bytes()


def test_modules_import_each_other_by_relative_path_so_the_version_carries_over() -> None:
    absolute = re.compile(r"""(?:from|import)\s*\(?\s*['"`]/""")
    modules = [p for p in (ADMIN_STATIC_DIR / "js").rglob("*.js")]
    assert modules and not [p.name for p in modules if absolute.search(p.read_text(encoding="utf-8"))]


def test_a_versioned_address_keeps_the_headers_and_cannot_leave_the_folder(client: TestClient) -> None:
    ok = client.get("/admin/static/v/0123456789ab/js/main.js")
    assert ok.status_code == 200 and "script-src 'self'" in ok.headers["content-security-policy"]
    assert (
        "unsafe-inline" in client.get("/admin/static/v/0123456789ab/terminal.html").headers["content-security-policy"]
    )
    assert client.get("/admin/static/v/0123456789ab/%2e%2e/static_app.py").status_code == 404
    assert client.get("/admin/static/v/nope/js/main.js").status_code == 404
