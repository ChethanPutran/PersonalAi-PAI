"""``provider: auto`` settings for maps and web_search (PAI-BIP-010): validation, the free default order, the Settings
warning when nothing in the order is ready, and the live reload."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from pai.api.routes.system import provider_settings_warnings
from pai.config import settings_admin as S
from pai.config.app import Config
from pai.config.models.maps import MapsConfig
from pai.config.models.web_search import WebSearchConfig
from pai.config.reload import _group_of, _reload_maps, _reload_web_search
from pai.maps.service import MapsService
from pai.websearch.service import WebSearchService


@pytest.mark.parametrize("model", [MapsConfig, WebSearchConfig])
@pytest.mark.parametrize(
    "order,message",
    [
        (["nope"], "Input should be"),
        ([], "at least one provider"),
        (["auto"], "'auto' cannot be one of them"),
    ],
)
def test_auto_order_names_only_real_providers_at_least_once(model, order, message):
    with pytest.raises(ValidationError, match=message):
        model(provider="auto", auto_order=order)


def test_duplicates_and_bad_cooldowns_are_refused():
    with pytest.raises(ValidationError, match="more than once"):
        WebSearchConfig(auto_order=["brave", "duckduckgo", "brave"])
    with pytest.raises(ValidationError):
        MapsConfig(auto_cooldown_seconds=0)


def test_the_default_order_has_free_providers_only():
    assert MapsConfig(provider="auto").effective_auto_order() == ["osm"]
    assert WebSearchConfig(provider="auto").effective_auto_order() == ["duckduckgo", "searxng"]
    assert WebSearchConfig(provider="auto", auto_order=["tavily"]).effective_auto_order() == ["tavily"]


def test_a_named_provider_ignores_auto_order():
    s = MapsService(MapsConfig(provider="google", auto_order=["osm"]), None)
    assert s.chain is None and s.provider.name == "google"


def test_the_settings_schema_offers_an_ordered_list_of_real_providers_only():
    schema = Config.model_json_schema()
    defs = schema["$defs"]
    for section, names in (("MapsConfig", {"osm", "google"}), ("WebSearchConfig", {"duckduckgo", "brave"})):
        prop = defs[section]["properties"]["auto_order"]
        items = next(a for a in prop["anyOf"] if a.get("type") == "array")["items"]
        assert "auto" not in items["enum"] and names <= set(items["enum"]) and prop["x-ordered"] is True
        assert defs[section]["properties"]["provider"]["x-provider-family"] in ("maps", "web_search")


def test_settings_accept_auto_and_refuse_a_bad_order_with_the_real_config_model():
    schema = Config.model_json_schema()
    new = S.apply_changes(Config, schema, {}, {}, {"maps.provider": "auto", "maps.auto_order": ["google", "osm"]})
    assert new["maps"]["auto_order"] == ["google", "osm"]
    with pytest.raises(S.SettingsError) as e:
        S.apply_changes(Config, schema, {}, {}, {"web_search.auto_order": ["brave", "brave"]})
    assert any(err["path"].startswith("web_search.auto_order") for err in e.value.errors)


def test_auto_with_nothing_ready_is_saved_with_a_warning_naming_what_to_set():
    ctx = SimpleNamespace(
        maps=MapsService(MapsConfig(), None),
        web_search=WebSearchService(WebSearchConfig(), SimpleNamespace(web_search_brave_api_key="SECRET-KEY")),
    )
    warns = provider_settings_warnings(
        ctx,
        {
            "maps": {"provider": "auto", "auto_order": ["google"]},
            "web_search": {"provider": "auto", "auto_order": ["tavily"]},
        },
    )
    assert [w["path"] for w in warns] == ["maps.auto_order", "web_search.auto_order"]
    assert "MAPS__GOOGLE_API_KEY" in warns[0]["message"] and "WEB_SEARCH__TAVILY_API_KEY" in warns[1]["message"]
    ok = provider_settings_warnings(ctx, {"web_search": {"provider": "auto", "auto_order": ["brave"]}})
    assert ok == [] and "SECRET-KEY" not in str(warns)
    assert provider_settings_warnings(ctx, {"maps": {"provider": "osm"}}) == []  # named: nothing to warn about


def test_the_new_settings_are_reloaded_live_and_the_reload_resets_the_circuits():
    assert _group_of("maps.auto_order") == "maps" and _group_of("web_search.auto_cooldown_seconds") == "web_search"
    ctx = SimpleNamespace(maps=MapsService(MapsConfig(), None), web_search=WebSearchService(WebSearchConfig(), None))
    cfg = SimpleNamespace(
        maps=MapsConfig(provider="auto", auto_order=["osm"]),
        web_search=WebSearchConfig(provider="auto", auto_order=["duckduckgo"], auto_cooldown_seconds=30),
    )
    assert _reload_maps(ctx, cfg) == "auto: osm" and ctx.maps.chain is not None
    first = ctx.web_search.chain
    assert _reload_web_search(ctx, cfg) == "auto: duckduckgo" and ctx.web_search.chain.cooldown_seconds == 30
    assert _reload_web_search(ctx, cfg) and ctx.web_search.chain is not first  # a fresh chain: circuits closed
