"""HTTP level, on the real app (PAI-BIP-010): `GET /admin/providers` lists every maps and web search provider with its
readiness and never a key; the probe route is admin only, makes one call through a FAKE transport, is rate limited per
provider and audited. Nothing here reaches an outside service."""

import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent / "leaks"))
from helpers import isolated_config

from pai.server.factory import create_application

API = "/api/v1"


def signup(client, email):
    r = client.post(f"{API}/auth/register", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code in (200, 201), r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    app = create_application(isolated_config(tmp_path_factory.mktemp("providers")))
    with TestClient(app) as client:
        admin, bob = signup(client, "admin@example.com"), signup(client, "bob@example.com")  # first account = admin
        yield client, admin, bob, app.state.context


def test_every_provider_of_both_families_is_listed_with_readiness_and_no_key(world, monkeypatch):
    client, admin, bob, ctx = world
    assert client.get(f"{API}/admin/providers", headers=bob).status_code == 403
    ctx.web_search.providers["brave"].api_key = "BRAVE-SECRET-VALUE"  # as if set in .env
    tavily_key, ctx.web_search.providers["tavily"].api_key = ctx.web_search.providers["tavily"].api_key, None
    try:  # tavily's key unset whatever the developer's shell exports
        body = client.get(f"{API}/admin/providers", headers=admin).json()
    finally:
        ctx.web_search.providers["brave"].api_key = None
        ctx.web_search.providers["tavily"].api_key = tavily_key
    families = {f["family"]: f for f in body["families"]}
    assert {p["provider"] for p in families["maps"]["providers"]} == {"osm", "google"}
    assert {p["provider"] for p in families["web_search"]["providers"]} == {
        "duckduckgo",
        "searxng",
        "brave",
        "tavily",
        "serper",
        "serpapi",
        "exa",
        "firecrawl",
    }
    rows = {p["provider"]: p for p in families["web_search"]["providers"]}
    assert rows["brave"]["state"] == "ready" and rows["tavily"]["state"] == "missing_key"
    assert rows["tavily"]["env_var"] == "WEB_SEARCH__TAVILY_API_KEY" and rows["searxng"]["state"] == "missing_url"
    assert families["maps"]["mode"] in ("named", "auto") and "BRAVE-SECRET-VALUE" not in str(body)
    assert any(p["family"] == "maps" for p in body["providers"])  # the active-provider list is still there


def test_the_probe_is_admin_only_rate_limited_audited_and_uses_the_fake_transport(world, monkeypatch):
    client, admin, bob, ctx = world
    seen, audits = [], []
    monkeypatch.setattr(ctx.admin, "audit", lambda admin_id, action, **detail: audits.append((action, detail)))
    ctx.maps.providers["osm"]._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: (seen.append(str(r.url)), httpx.Response(200, json=[{"lat": "48.8", "lon": "2.3", "name": "x"}]))[
                1
            ]
        )
    )
    monkeypatch.setattr("pai.maps.providers.osm._nominatim_gate.wait", _no_wait)
    url = f"{API}/admin/providers/maps/osm/probe"
    assert client.post(url, headers=bob).status_code == 403 and seen == []
    first = client.post(url, headers=admin)
    assert first.status_code == 200, first.text
    assert first.json()["ok"] is True and first.json()["provider"] == "osm" and len(seen) == 1
    again = client.post(url, headers=admin)
    assert again.status_code == 429 and "Retry-After" in again.headers and len(seen) == 1
    assert [a for a, _ in audits] == ["provider_probe", "provider_probe"]
    assert audits[0][1]["outcome"] == "ok" and audits[1][1]["outcome"] == "rate_limited"
    listed = client.get(f"{API}/admin/providers", headers=admin).json()
    osm = next(p for f in listed["families"] if f["family"] == "maps" for p in f["providers"] if p["provider"] == "osm")
    assert osm["last_probe"]["ok"] is True and osm["state"] == "ready"  # shown next to readiness, never changes it
    assert client.post(f"{API}/admin/providers/maps/nope/probe", headers=admin).status_code == 404
    assert client.post(f"{API}/admin/providers/voice/whisper/probe", headers=admin).status_code == 404


async def _no_wait():
    return None


def test_nothing_probes_on_its_own(world):
    _client, _admin, _bob, ctx = world
    assert ctx.web_search.probes.last == {}  # no probe without the admin asking (the other test probed maps only)


def test_generation_and_ocr_engines_are_listed_per_kind_without_a_probe_or_a_key(world):
    client, admin, _bob, ctx = world
    ctx.generation.providers["openai"].api_key = "OPENAI-SECRET-VALUE"
    try:
        body = client.get(f"{API}/admin/providers", headers=admin).json()
    finally:
        ctx.generation.providers["openai"].api_key = None
    families = {f["family"]: f for f in body["families"]}
    for kind in ("image", "audio", "video"):
        fam = families[f"generation.{kind}"]
        assert fam["probe"] is False and {p["provider"] for p in fam["providers"]} == {"openai", "gemini"}
    gem = next(p for p in families["generation.image"]["providers"] if p["provider"] == "gemini")
    assert gem["state"] == "missing_key" and gem["env_var"] == "GENERATION__GEMINI_API_KEY"
    assert families["ocr"]["probe"] is False and {p["provider"] for p in families["ocr"]["providers"]} == {
        "tesseract",
        "vision",
    }
    assert families["maps"]["probe"] is True and "OPENAI-SECRET-VALUE" not in str(body)
    assert client.post(f"{API}/admin/providers/generation.image/openai/probe", headers=admin).status_code == 404
