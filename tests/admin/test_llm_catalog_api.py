"""`GET /system/llm/catalog` (design PAI-LLM-011): the route catalogue, provider kinds and key status for Settings."""

from pai.common.enums.llm import LLMProviderName, LLMRouteName


def test_the_catalog_lists_every_route_every_kind_and_whether_each_provider_has_its_key(harness, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDERS__AIROUTER__API_KEY", "sk-test-not-shown")
    monkeypatch.delenv("LLM_PROVIDERS__LOCAL__API_KEY", raising=False)
    r = harness.client.get("/api/v1/system/llm/catalog", headers=harness.H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [x["name"] for x in body["routes"]] == [str(n) for n in LLMRouteName]
    kinds = {k["kind"]: k for k in body["kinds"]}
    assert set(kinds) == {str(k) for k in LLMProviderName}
    assert kinds["local"]["needs_key"] is False and kinds["airouter"]["default_base_url"].startswith("https://")
    providers = {p["id"]: p for p in body["providers"]}
    assert providers["local"]["key_set"] is False  # no variable set for it: reported, never invented
    assert providers["airouter"]["api_key_env"] == "LLM_PROVIDERS__AIROUTER__API_KEY"  # its own variable (ISS-0368)
    assert providers["airouter"]["key_set"] is True and providers["airouter"]["key_from_legacy"] is False
    assert "sk-test-not-shown" not in r.text  # only whether a key is set, never the key


def test_the_catalog_says_when_a_key_comes_only_from_the_shared_legacy_variable(harness, monkeypatch):
    monkeypatch.delenv("LLM_PROVIDERS__AIROUTER__API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER__API_KEY", "sk-test-not-shown")
    r = harness.client.get("/api/v1/system/llm/catalog", headers=harness.H)
    providers = {p["id"]: p for p in r.json()["providers"]}
    assert providers["airouter"]["key_set"] is True and providers["airouter"]["key_from_legacy"] is True
    assert providers["local"]["key_set"] is False  # the shared variable is never another provider's key
    assert "sk-test-not-shown" not in r.text


def test_the_catalog_is_admin_only(harness):
    assert harness.client.get("/api/v1/system/llm/catalog", headers=harness.user["h"]).status_code == 403
