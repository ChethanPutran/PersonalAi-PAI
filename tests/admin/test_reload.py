"""Reload saved settings into the RUNNING server: what applies live, what needs a restart, and that a bad
configuration changes nothing."""

import asyncio
import copy
from types import SimpleNamespace

from admin_helpers import isolated_config

from pai.app_context import create_app_context
from pai.config import settings_admin as S
from pai.config.reload import LIVE_GROUPS, diff_settings, reload_settings


def make(tmp_path):
    """A fresh app context (its own router, voice service, tracker) and the config the 'saved settings' will be."""
    cfg = isolated_config(tmp_path)
    new = cfg.model_copy(deep=True)  # taken BEFORE the context fills in runtime defaults
    return create_app_context(cfg), new


async def run(ctx, new):
    return await reload_settings(ctx, lambda: new.model_copy(deep=True))  # Config() is a fresh object on every reload


def test_diff_lists_changed_leaf_paths_and_ignores_secrets_only_changes():
    a = {"voice": {"stt": "auto", "airouter": {"voice": "alloy"}}, "x": 1}
    b = {"voice": {"stt": "auto", "airouter": {"voice": "nova"}}, "x": 1, "y": 2}
    assert diff_settings(a, b) == ["voice.airouter.voice", "y"]
    assert diff_settings(a, a) == []


async def test_nothing_changed_nothing_applied(tmp_path):
    ctx, new = make(tmp_path)
    r = await run(ctx, new)
    assert r == {"ok": True, "applied": [], "failed": [], "restart_required": [], "unchanged": True}


async def test_models_routes_and_prices_apply_live(tmp_path):
    from pai.config.models.llm import LLMProviderEntry, ModelPrice, RouteTarget

    ctx, new = make(tmp_path)
    router = ctx.orchestrator.planner.llm
    old_default = router.default_route.model
    # a second server added next to the hosted one, and the planner moved onto it (design PAI-LLM-011)
    new.llm_providers["gpu_box"] = LLMProviderEntry(kind="local", base_url="http://gpu:8000/v1")
    new.llm_routes["planner"] = RouteTarget(provider="gpu_box", model="Qwen/Qwen3-32B-AWQ")
    new.llm_routes["default"] = RouteTarget(provider="airouter", model="google/gemini-3-flash")
    new.llm_pricing = {"google/gemini-3-flash": ModelPrice(input_per_million=1, output_per_million=2)}
    r = await run(ctx, new)
    assert r["ok"] and [a["group"] for a in r["applied"]] == ["llm"] and r["restart_required"] == []
    planner = router.resolve_route("planner")
    assert (planner.provider, planner.model) == ("gpu_box", "Qwen/Qwen3-32B-AWQ")
    assert router.kind_of("gpu_box") == "local" and router.kind_of(router.resolve_route("chat").provider) == "airouter"
    assert router.default_route.model == "google/gemini-3-flash" != old_default
    assert router.pricing["google/gemini-3-flash"].input_per_million == 1  # the override wins over models.yaml
    assert (
        router.get_provider(router.default_route.provider)
        .price_book.price_for("google/gemini-3-flash")
        .output_per_million
        == 2
    )
    assert ctx.model_roles["planner"] == "Qwen/Qwen3-32B-AWQ"
    assert S.get_path(ctx.running_settings, "llm_routes.planner.provider") == "gpu_box"  # "running" moved
    assert (await run(ctx, new))["unchanged"] is True


async def test_reasoning_levels_apply_live_per_role(tmp_path):
    ctx, new = make(tmp_path)
    router = ctx.orchestrator.planner.llm
    new.llm_reasoning.planner = "medium"
    new.llm_reasoning.chat = "none"
    r = await run(ctx, new)
    assert r["ok"] and [a["group"] for a in r["applied"]] == ["llm"] and r["restart_required"] == []
    assert router._reasoning["planner"] == "medium" and router._reasoning["chat"] == "none"
    assert S.get_path(ctx.running_settings, "llm_reasoning.planner") == "medium"
    new.llm_reasoning.chat = None  # a role left empty goes back to the model's own default
    await run(ctx, new)
    assert "chat" not in router._reasoning


async def test_settings_that_need_a_restart_are_listed_and_not_marked_as_running(tmp_path):
    ctx, new = make(tmp_path)
    before_port = S.get_path(ctx.running_settings, "api.port")
    new.api.port = before_port + 1
    new.admin.history_retention_days = 3  # live
    r = await run(ctx, new)
    assert r["restart_required"] == ["api.port"] and [a["group"] for a in r["applied"]] == ["history"]
    assert S.get_path(ctx.running_settings, "api.port") == before_port  # still pending after the reload
    assert S.get_path(ctx.running_settings, "admin.history_retention_days") == 3
    assert ctx.admin.history.retention_days == 3
    assert (await run(ctx, new))["restart_required"] == ["api.port"]  # and it stays listed


async def test_voice_providers_are_rebuilt_with_the_new_models_and_prices(tmp_path):
    ctx, new = make(tmp_path)
    from pai.config.models.voice import STTProviderName, TTSProviderName

    new.voice.speech_to_text.provider, new.voice.text_to_speech.provider = (
        STTProviderName.AIROUTER,
        TTSProviderName.AIROUTER,
    )  # the test config uses fake voice
    new.voice.speech_to_text.airouter.api_key = new.voice.text_to_speech.airouter.api_key = "sk-air-v1-test"
    new.voice.speech_to_text.airouter.model = "openai/whisper-1"  # priced in models.yaml: 0.006/min
    new.voice.text_to_speech.airouter.voice = "nova"
    old_stt = ctx.voice.stt
    r = await run(ctx, new)
    assert r["ok"] and "voice" in [a["group"] for a in r["applied"]]
    assert ctx.voice.stt is not old_stt and ctx.voice.stt._model == "openai/whisper-1"
    assert (
        ctx.voice.stt._per_minute == 0.006 and ctx.voice.tts._default_voice == "nova"
    )  # price filled from the registry
    assert ctx.voice.config.text_to_speech.airouter.voice == "nova"


async def test_credits_follow_the_config_but_an_admin_set_balance_wins(tmp_path):
    ctx, new = make(tmp_path)
    tracker = ctx.orchestrator.planner.llm.cost_tracker
    new.llm_cost.initial_credits_usd = 5.0
    assert (await run(ctx, new))["applied"][0]["group"] == "credits"
    assert tracker.credits_summary()["initial_usd"] == 5.0 and tracker.credits_summary()["source"] == "config"
    tracker.set_credits(9.0)  # the admin sets a balance
    new.llm_cost.initial_credits_usd = 7.0
    await run(ctx, new)
    assert tracker.credits_summary()["initial_usd"] == 9.0 and tracker.credits_summary()["source"] == "admin"
    new.llm_cost.initial_credits_usd = None
    await run(ctx, new)
    tracker.clear_credits()
    assert tracker.credits_summary()["configured"] is False


async def test_a_configuration_that_cannot_load_changes_nothing(tmp_path):
    ctx, _new = make(tmp_path)
    router = ctx.orchestrator.planner.llm
    before = (router.default_route.model, dict(router._routes), dict(ctx.running_settings))

    def broken():
        raise ValueError("1 validation error for Config\napi.port\n  Input should be a valid integer")

    r = await reload_settings(ctx, broken)
    assert r["ok"] is False and "could not be loaded" in r["error"] and r["applied"] == []
    assert (router.default_route.model, dict(router._routes), dict(ctx.running_settings)) == before


async def test_a_live_group_that_fails_leaves_the_running_system_as_it_was(tmp_path):
    ctx, new = make(tmp_path)
    router = ctx.orchestrator.planner.llm
    router_before = (router.default_route.model, set(router._routes))
    from pai.config.models.llm import LLMProviderEntry, RouteTarget

    # a hosted provider whose key variable is not set cannot be built, and a route uses it
    new.llm_providers["keyless"] = LLMProviderEntry(kind="openrouter", api_key_env="PAI_TEST_UNSET_KEY_VARIABLE")
    new.llm_routes["planner"] = RouteTarget(provider="keyless", model="x/changed")
    new.admin.history_retention_days = 4  # an unrelated live group still applies
    r = await run(ctx, new)
    assert (
        r["ok"] is False
        and [f["group"] for f in r["failed"]] == ["llm"]
        and [a["group"] for a in r["applied"]] == ["history"]
    )
    assert (router.default_route.model, set(router._routes)) == router_before
    assert router.resolve_route("planner").model != "x/changed"
    assert S.get_path(ctx.running_settings, "llm_routes.planner.model") != "x/changed"  # still pending
    assert "PAI_TEST_UNSET_KEY_VARIABLE" in r["failed"][0]["error"]  # the error says which .env variable is missing


def test_every_live_prefix_maps_to_exactly_one_group():
    seen = [p for prefixes in LIVE_GROUPS.values() for p in prefixes]
    assert len(seen) == len(set(seen))


# ── the endpoint ────────────────────────────────────────────────────────────


def test_reload_endpoint_applies_saved_settings_and_leaves_the_admin_session_alone(harness, tmp_path):
    from pai.config.app import Config

    ctx = harness.ctx
    base = Config.model_validate(copy.deepcopy(ctx.running_settings))  # exactly what the harness server runs with
    saved = base.model_copy(deep=True)
    saved.admin.history_retention_days = 11
    saved.api.port = base.api.port + 5
    old_loader, _old_path = ctx.settings_loader, ctx.settings_overrides_path
    ctx.settings_loader = lambda: saved
    try:
        r = harness.client.post("/api/v1/system/reload", headers=harness.H)
        assert r.status_code == 200
        body = r.json()
        assert (
            [a["group"] for a in body["applied"]] == ["history"]
            and body["restart_required"] == ["api.port"]
            and body["ok"] is True
        )
        assert "schema" in body["settings"] and ctx.admin.history.retention_days == 11
        # the admin session still works: same token, no re-login
        assert harness.client.get("/api/v1/admin/overview", headers=harness.H).status_code == 200
        ctx.settings_loader = lambda: (_ for _ in ()).throw(ValueError("bad yaml"))
        bad = harness.client.post("/api/v1/system/reload", headers=harness.H).json()
        assert bad["ok"] is False and harness.client.get("/api/v1/admin/overview", headers=harness.H).status_code == 200
    finally:
        ctx.settings_loader = old_loader
        ctx.admin.history.retention_days = 7


async def test_app_look_applies_live(tmp_path):
    """appearance.look (PAI-FE-011) is read from the running settings, so a reload changes what clients get."""
    from pai.appearance import current_look
    from pai.common.enums.appearance import AppLook

    ctx, new = make(tmp_path)
    new.appearance.look = AppLook.HUD
    r = await run(ctx, new)
    assert r["ok"] and [a["group"] for a in r["applied"]] == ["appearance"] and r["restart_required"] == []
    assert current_look(ctx.running_settings) is AppLook.HUD


async def test_the_credit_currency_follows_the_config_live(tmp_path):
    ctx, new = make(tmp_path)
    tracker = ctx.orchestrator.planner.llm.cost_tracker
    assert tracker.credits_summary()["currency"] == "USD" and tracker.credits_summary()["usd_exchange_rate"] == 1.0
    new.llm_cost.currency, new.llm_cost.usd_exchange_rate = "INR", 85.5
    assert "credits" in [a["group"] for a in (await run(ctx, new))["applied"]]
    summary = tracker.credits_summary()
    assert summary["currency"] == "INR" and summary["usd_exchange_rate"] == 85.5


async def test_replacing_failed_steps_applies_live(tmp_path):
    """Saved as on, it stayed off until a restart, so a request whose step failed was never replanned (ISS-0511)."""
    ctx, new = make(tmp_path)
    assert ctx.orchestrator.replan_on_failure is True  # the default (PAI-ORCH-046, 4.8)
    ctx.orchestrator.replan_on_failure = False
    new.orchestration.replan_on_failure, new.orchestration.replan_max_attempts = True, 2
    r = await run(ctx, new)
    assert r["ok"] and r["restart_required"] == [] and [a["group"] for a in r["applied"]] == ["planning"]
    assert ctx.orchestrator.replan_on_failure is True and ctx.orchestrator.replan_max_attempts == 2


async def test_how_the_planners_tools_are_chosen_applies_live(tmp_path):
    from pai.common.enums.planning import CapabilityRetrievalMode, CapabilityWordRanking

    ctx, new = make(tmp_path)
    decomposer = ctx.orchestrator.planner.goal_decomposer
    new.orchestration.capability_retrieval = True
    new.orchestration.capability_retrieval_mode = CapabilityRetrievalMode.LLM
    r = await run(ctx, new)
    assert r["ok"] and r["restart_required"] == [] and r["applied"][0]["group"] == "tool_selection"
    assert decomposer.capability_retrieval and decomposer.capability_retriever.llm is not None
    new.orchestration.capability_retrieval_mode = CapabilityRetrievalMode.KEYWORDS
    new.orchestration.capability_keyword_ranking = CapabilityWordRanking.BM25
    r = await run(ctx, new)
    assert r["applied"][0]["detail"] == "tool selection: keywords, bm25 keywords" and r["restart_required"] == []
    assert decomposer.capability_retriever.llm is None  # no model can be asked any more
    assert S.get_path(ctx.running_settings, "orchestration.capability_retrieval_mode") == "keywords"


async def test_the_tool_index_is_built_before_the_first_request_and_after_a_reload(tmp_path, monkeypatch):
    """Saving the settings used to leave an empty index: the next request timed out on it and saw every tool."""
    from pai.common.enums.planning import CapabilityRetrievalMode
    from pai.planning.capability_index import CapabilityIndex

    built: list[tuple[CapabilityIndex, set[str]]] = []

    async def warm(self: CapabilityIndex, capabilities: dict[str, object]) -> None:
        built.append((self, set(capabilities)))

    monkeypatch.setattr(CapabilityIndex, "warm", warm)
    ctx, new = make(tmp_path)
    orchestrator = ctx.orchestrator
    orchestrator.memory_manager.vector_store = SimpleNamespace(embed=None)  # it owns the embedding model
    new.orchestration.capability_retrieval = True
    new.orchestration.capability_retrieval_mode = CapabilityRetrievalMode.TOOLS
    assert (await run(ctx, new))["ok"] and built == []  # not started yet: `initialize` warms it
    orchestrator._initialized = True
    new.orchestration.capability_rag_timeout_seconds = 3.0
    first = orchestrator.planner.goal_decomposer.capability_retriever.index
    first._vectors["kept"] = [1.0]
    assert (await run(ctx, new))["ok"]
    await asyncio.sleep(0)
    index, tools = built[0]
    assert index is orchestrator.planner.goal_decomposer.capability_retriever.index and index is not first
    assert "kept" in index._vectors and {"notes.create", "web.search"} <= tools
    new.orchestration.capability_retrieval_mode = CapabilityRetrievalMode.KEYWORDS
    await run(ctx, new)
    await asyncio.sleep(0)
    assert len(built) == 1  # nothing to build for word matching


async def test_the_language_of_plans_applies_live(tmp_path):
    from pai.common.enums.planning import PlanLanguage

    ctx, new = make(tmp_path)
    assert ctx.orchestrator.planner.plan_language is PlanLanguage.SCRIPT  # the default (PAI-ORCH-046, 4.6)
    new.orchestration.plan_language = PlanLanguage.JSON
    new.orchestration.plan_language_fallback = False
    new.orchestration.script_group_approvals = True
    new.orchestration.script_changing_loops = True
    new.orchestration.script_schedules = False
    r = await run(ctx, new)
    assert r["ok"] and r["restart_required"] == [] and [a["group"] for a in r["applied"]] == ["planning"]
    assert ctx.orchestrator.planner.plan_language is PlanLanguage.JSON
    assert ctx.orchestrator.planner.plan_language_fallback is False
    assert ctx.orchestrator.script_group_approvals is True
    assert ctx.orchestrator.planner.script_changing_loops is True
    assert ctx.orchestrator.planner.script_schedules is False
    jobs = ctx.orchestrator.scheduler_service.script_runner  # the scheduler asks for the switch before each run
    assert jobs is ctx.orchestrator.scheduler_service.validator.scripts and jobs._enabled() is False
