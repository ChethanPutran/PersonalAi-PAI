"""Reload the saved settings into the RUNNING server, without a restart and without touching the admin session.

A full in-process rebuild would drop every connected device and interrupt running tasks, so this reloads what can be
swapped safely and says plainly what cannot:

  applied live            llm_providers, llm_routes, llm_reasoning, llm_pricing, models_file (+ the prices in models.yaml)  -> LLMRouter
                          voice (providers, models, prices, limits)                                         -> VoiceService
                          llm_cost.initial_credits_usd, currency, usd_exchange_rate                         -> CostTracker
                          admin.history_retention_days                                                      -> AdminHistory
                          web_search, maps, generation (providers, keys, auto order)                       -> their services
                          tracing.*, context.summary, memory.curation, appearance, alerts, backups schedule, situation -> their owners (see LIVE_GROUPS)
                          orchestration.planning_strategy (+ staged_planning_max_stages)      -> TaskOrchestrator.strategies
                          orchestration.plan_language, plan_language_fallback, script_changing_loops,
                          script_schedules                                                     -> Planner
                          orchestration.script_group_approvals                                 -> TaskOrchestrator
                          orchestration.capability_* (how the planner's tools are chosen)  -> GoalDecomposer.capability_retriever
  needs a restart         everything else (ports, database, storage, security, executors, ...)

Nothing is half-applied: the new configuration is loaded and validated first, each live group either applies or reports
why it did not, and `running_settings` only moves for what really changed.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Mapping
from typing import Any

from loguru import logger

from pai.config import settings_admin as S
from pai.situation.handlers import SITUATION_ID

# path prefixes that can be applied to a running server, and the group that applies them
LIVE_GROUPS: dict[str, tuple[str, ...]] = {
    "llm": ("llm_providers", "llm_routes", "llm_reasoning", "llm_pricing", "models_file", "llm_context"),
    "voice": ("voice",),
    "credits": ("llm_cost.initial_credits_usd", "llm_cost.currency", "llm_cost.usd_exchange_rate"),
    "history": ("admin.history_retention_days",),
    "web_search": ("web_search",),
    "maps": ("maps",),
    "generation": ("generation",),
    "tracing": ("tracing.tool_results", "tracing.warn_repeated_min_bytes"),
    "summary": ("context.summary",),
    "memory_curation": ("memory.curation",),
    "memory_learning": ("memory.learning",),
    "appearance": ("appearance",),
    "alerts": ("alerts",),
    "situation": ("situation",),
    "suggestions": ("suggestions",),
    "backups": ("backups.enabled", "backups.schedule", "backups.at", "backups.weekday", "backups.keep_last", "backups.include_files"),
    "skills": ("skills.enabled", "skills.max_per_user", "skills.max_body_chars", "skills.run_retention_days",
               "skills.max_offered", "skills.max_offered_chars"),
    "planning": (
        "orchestration.planning_strategy",
        "orchestration.plan_language",
        "orchestration.plan_language_fallback",
        "orchestration.script_group_approvals",
        "orchestration.script_changing_loops",
        "orchestration.script_schedules",
        "orchestration.staged_planning_max_stages",
        "orchestration.hierarchical_max_steps",
        "orchestration.hierarchical_max_tasks_per_step",
        "orchestration.hierarchical_max_total_tasks",
        "orchestration.hierarchical_max_planner_calls",
        "orchestration.hierarchical_revise",
        "orchestration.replan_on_failure",
        "orchestration.replan_max_attempts",
        "orchestration.explore_on_failure",
        "orchestration.explore_max_steps",
        "orchestration.explore_max_seconds",
        "orchestration.explore_max_prompt_tokens",
        "orchestration.step_repair",
        "orchestration.step_repair_max_tries",
        "orchestration.step_repair_max_answers",
        "orchestration.step_repair_max_seconds",
        "orchestration.step_repair_max_steps",
        "orchestration.requirement_checklist",
        "orchestration.plan_check_llm",
        "orchestration.outcome_check_judge",
    ),
    "tool_selection": (
        "orchestration.capability_retrieval",
        "orchestration.capability_retrieval_mode",
        "orchestration.tool_search_on_refusal",
        "orchestration.tool_search_by_planner",
        "orchestration.tool_search_limit",
        "orchestration.tool_search_max_asks",
        "orchestration.capability_retrieval_families",
        "orchestration.capability_keyword_ranking",
        "orchestration.capability_rag_families",
        "orchestration.capability_rag_timeout_seconds",
        "orchestration.capability_selector_route",
        "orchestration.capability_selector_timeout_seconds",
        "orchestration.compact_tool_text",
    ),
}


def _group_of(path: str) -> str | None:
    for group, prefixes in LIVE_GROUPS.items():
        if any(path == p or path.startswith(p + ".") for p in prefixes):
            return group
    return None


def diff_settings(running: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """Leaf setting paths whose value differs between two (secret-free) config dumps."""
    a, b = S.flatten(running), S.flatten(new)
    return sorted(p for p in set(a) | set(b) if a.get(p, None) != b.get(p, None))


# ─────────────────────────────────────────────────────── the live groups


def _fill_voice_prices(config: Any, registry: Any) -> Any:
    """Voice prices that are null in the config come from models.yaml (the same rule as at startup).
    Returns (the AIRouter speech-to-text section, the AIRouter text-to-speech section)."""
    stt, tts = config.voice.speech_to_text.airouter, config.voice.text_to_speech.airouter
    if stt.cost_per_minute_usd is None:
        stt.cost_per_minute_usd = registry.stt_price(stt.model)
    if tts.cost_per_1k_chars_usd is None:
        tts.cost_per_1k_chars_usd = registry.tts_price(tts.model)
    return stt, tts


def _reload_llm(context: Any, config: Any) -> str:
    from pai.config.model_registry import check_configured, load_registry
    from pai.llm.router import config_route_models, config_router_inputs

    registry = load_registry(config.models_file)
    pricing = {**registry.llm_pricing(), **config.llm_pricing}
    router = context.orchestrator.planner.llm
    router.reconfigure_from(
        **config_router_inputs(config),
        pricing=pricing,
        reasoning=config.llm_reasoning.as_map(),
        reasoning_support=registry.reasoning_support(),
        context=config.llm_context,
        context_windows=registry.context_windows(),
    )
    air_stt, air_tts = _fill_voice_prices(config, registry)
    roles, kinds = config_route_models(config)
    context.model_registry = registry
    context.model_roles = {**roles, "stt": air_stt.model or "", "tts": air_tts.model or ""}
    for note in [
        *registry.warnings,
        *check_configured(
            registry, roles, stt=air_stt.model, tts=air_tts.model, reasoning=config.llm_reasoning.as_map(), kinds=kinds
        ),
    ]:
        logger.warning("models registry: {}", note)
    used = sorted({t.provider for t in config.llm_routes.values()})
    return f"providers {', '.join(used)}, {len(config.llm_routes)} route(s), {len(pricing)} priced model(s)"


def _reload_voice(context: Any, config: Any) -> str:
    voice = getattr(context, "voice", None)
    if voice is None:
        return "voice is not configured"
    from pai.config.model_registry import load_registry

    _fill_voice_prices(config, load_registry(config.models_file))
    tracker = getattr(context.orchestrator.planner.llm, "cost_tracker", None)
    voice.reload(config.voice, cost_tracker=tracker)
    from pai.voice.whisper_install import schedule_kokoro_install, schedule_whisper_install

    # A newly chosen Whisper or Kokoro model is installed on the speech server (pai-whisper).
    note = "; ".join(filter(None, (schedule_whisper_install(config.voice), schedule_kokoro_install(config.voice))))
    state = "voice available" if voice.available else f"voice unavailable: {voice.unavailable_reason}"
    return f"{state}; {note}" if note else state


def _reload_credits(context: Any, config: Any) -> str:
    tracker = getattr(context.orchestrator.planner.llm, "cost_tracker", None)
    if tracker is None:
        return "cost tracking is off"
    tracker.set_initial_credits(config.llm_cost.initial_credits_usd)
    tracker.set_currency(config.llm_cost.currency, config.llm_cost.usd_exchange_rate)
    return "credits updated"


def _reload_summary(context: Any, config: Any) -> str:
    summarizer = getattr(context, "session_summarizer", None)
    if summarizer is None:
        return "session summary is not set up"
    summarizer.configure(config.context.summary)
    return "session summary on" if config.context.summary.enabled else "session summary off"


def _reload_memory_learning(context: Any, config: Any) -> str:
    memory = getattr(getattr(context, "orchestrator", None), "memory_manager", None)
    lessons = getattr(memory, "repair_lessons", None)
    if lessons is None:
        return "repair lessons are not set up"
    lessons.apply_config(config.memory.learning)
    if (names := getattr(memory, "known_names", None)) is not None:
        names.apply_config(config.memory.learning)
    on = config.memory.learning
    return f"repair lessons {'on' if on.repair_lessons else 'off'}, known names {'on' if on.known_names else 'off'}"


def _reload_memory_curation(context: Any, config: Any) -> str:
    memory = getattr(getattr(context, "orchestrator", None), "memory_manager", None)
    curator = getattr(memory, "curator", None)
    if curator is None:
        return "memory curation is not set up"
    curator.configure(config.memory.curation)
    return "memory curation on" if config.memory.curation.enabled else "memory curation off (rules only)"


def _reload_history(context: Any, config: Any) -> str:
    history = getattr(getattr(context, "admin", None), "history", None)
    if history is None:
        return "admin history is off"
    history.retention_days = max(1, int(config.admin.history_retention_days))
    return f"keeping {history.retention_days} day(s)"


def _reload_web_search(context: Any, config: Any) -> str:
    svc = getattr(context, "web_search", None)
    if svc is None:
        return "web search is not set up"
    summary: str = svc.reconfigure(config.web_search)
    return summary


def _reload_maps(context: Any, config: Any) -> str:
    svc = getattr(context, "maps", None)
    if svc is None:
        return "maps is not set up"
    summary: str = svc.reconfigure(config.maps)
    return summary


def _reload_generation(context: Any, config: Any) -> str:
    svc = getattr(context, "generation", None)
    if svc is None:
        return "generation is not set up"
    summary: str = svc.reconfigure(config.generation)
    return summary


def _reload_tracing(context: Any, config: Any) -> str:
    from pai_trace.sensitive import configure_result_capture
    from pai_trace.tracer import configure_repeat_warning

    mode = configure_result_capture(config.tracing.tool_results, environment=config.app.environment)
    size = configure_repeat_warning(config.tracing.warn_repeated_min_bytes)
    return f"tool results in traces: {mode}; repeated-value warning from {size or 'off'} bytes"


def _reload_appearance(context: Any, config: Any) -> str:
    """Nothing to swap: ``GET /appearance`` and the web pages read the look from the running settings, which the
    reload updates after this returns (PAI-FE-011)."""
    return f"app look: {config.appearance.look.value} (clients pick it up on their next start or resume)"


def _reload_backups(context: Any, config: Any) -> str:
    """Hand the new schedule and retention to the running BackupService (PAI-API-008); the folder stays."""
    service = getattr(context, "backups", None)
    if service is None:
        return "backups are not running on this server"
    service.update_config(config.backups)
    b = config.backups
    return f"backups: {'on' if b.enabled else 'off'}, {b.schedule.value} at {b.at} UTC, keep {b.keep_last}"


def _reload_skills(context: Any, config: Any) -> str:
    """Hand the switch and the limits to the running SkillService (PAI-ORCH-023); a run already going is untouched."""
    service = getattr(context, "skills", None)
    if service is None:
        return "skills are not running on this server"
    service.update_config(config.skills)
    return f"skills: {'on' if config.skills.enabled else 'off'}"


def _reload_planning(context: Any, config: Any) -> str:
    """Swap the planning strategy registry (PAI-ORCH-031). A request already running keeps the strategy it started
    with (it holds its own reference); the new registry is built completely before the single assignment."""
    from pai.common.enums.planning import PlanningStrategyName
    from pai.planning.strategies import build_registry

    orchestrator = context.orchestrator
    registry = build_registry(config.orchestration)
    staged = registry.default is PlanningStrategyName.STAGED
    # the flags direct callers (a resume, the decomposer without a request context) still read, kept in step
    orchestrator.staged_planning = staged
    orchestrator.staged_max_stages = config.orchestration.staged_planning_max_stages
    decomposer = getattr(orchestrator.planner, "goal_decomposer", None)
    if decomposer is not None:
        decomposer.staged_planning = staged
    orchestrator.strategies = registry
    # the model-backed goal checks (PAI-ORCH-035): plain flags, swapped as a whole
    orchestrator.apply_goal_check_flags(config.orchestration)
    orchestrator.apply_repair_settings(config.orchestration)
    orchestrator.apply_plan_language(config.orchestration)
    o = config.orchestration
    logger.info(
        "goal checks: checklist {}, plan check {}, outcome judge {}",
        "on" if o.requirement_checklist else "off",
        "on" if o.plan_check_llm else "off",
        "on" if o.outcome_check_judge else "off",
    )
    return f"planning strategy: {registry.default.value}"


def _reload_tool_selection(context: Any, config: Any) -> str:
    """Swap how the tools the planner is shown are chosen (PAI-ORCH-003 section on capability retrieval)."""
    context.orchestrator.apply_tool_selection(config.orchestration)
    o = config.orchestration
    if not o.capability_retrieval:
        return "tool selection off: the planner is shown every tool"
    return f"tool selection: {o.capability_retrieval_mode.value}, {o.capability_keyword_ranking.value} keywords"


def _reload_alerts(context: Any, config: Any) -> str:
    """Hand the new rules to the running alert checks (PAI-OBS-010); the next check uses them."""
    service = getattr(context, "alerts", None)
    if service is not None:
        service.apply_config(config.alerts)
    on = sum(1 for name in type(config.alerts.rules).model_fields if getattr(config.alerts.rules, name).enabled)
    return f"alerts: {'on' if config.alerts.enabled else 'off'}, {on} rule(s) on"


def _reload_suggestions(context: Any, config: Any) -> str:
    service = getattr(context, "suggestions", None)
    if service is None:
        return "suggestions are not running on this server"
    service.apply_config(config.suggestions)
    return f"suggestions: {'on' if config.suggestions.enabled else 'off'}"


def _reload_situation(context: Any, config: Any) -> str:
    """Apply the limits and offer or hide `situation.get` (PAI-MEM-013); the capability lists are built again."""
    service = getattr(context, "situation", None)
    if service is None:
        return "the situation picture is not running on this server"
    service.apply_config(config.situation)
    router = context.orchestrator.capability_router
    router.builtin_registry.set_offered(SITUATION_ID, config.situation.enabled)
    router.invalidate()
    return f"situation: {'on' if config.situation.enabled else 'off'}"


_RELOADERS: dict[str, Callable[[Any, Any], str]] = {
    "llm": _reload_llm,
    "voice": _reload_voice,
    "credits": _reload_credits,
    "history": _reload_history,
    "web_search": _reload_web_search,
    "maps": _reload_maps,
    "generation": _reload_generation,
    "tracing": _reload_tracing,
    "summary": _reload_summary,
    "memory_curation": _reload_memory_curation,
    "memory_learning": _reload_memory_learning,
    "planning": _reload_planning,
    "tool_selection": _reload_tool_selection,
    "appearance": _reload_appearance,
    "alerts": _reload_alerts,
    "situation": _reload_situation,
    "suggestions": _reload_suggestions,
    "backups": _reload_backups,
    "skills": _reload_skills,
}


# ─────────────────────────────────────────────────────── the entry point


async def reload_settings(context: Any, load_config: Callable[[], Any]) -> dict[str, Any]:
    """Load the saved configuration and apply what can be applied live. Never raises for a bad configuration: the
    report says `ok: false` and nothing has been changed."""
    try:
        new_config = await asyncio.to_thread(load_config)
    except Exception as exc:  # noqa: BLE001 - a typo in overrides.yaml must not take the server down
        logger.warning("settings reload: saved settings could not be loaded: {}", str(exc).splitlines()[0][:300])
        return {
            "ok": False,
            "error": f"the saved settings could not be loaded: {str(exc).splitlines()[0][:300]}",
            "applied": [],
            "restart_required": [],
            "failed": [],
        }

    new_dump = S.strip_secrets(new_config.model_dump(mode="json"))
    running = S.strip_secrets(context.running_settings)
    changed = diff_settings(running, new_dump)
    live: dict[str, list[str]] = {}
    cold: list[str] = []
    for path in changed:
        group = _group_of(path)
        (live.setdefault(group, []) if group else cold).append(path)

    applied: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    new_running = copy.deepcopy(context.running_settings)
    for group in (g for g in LIVE_GROUPS if g in live):  # fixed order: llm before voice, credits, history
        paths = live[group]
        try:
            detail = _RELOADERS[group](context, new_config)
        except Exception as exc:  # noqa: BLE001 - one group failing must not stop the others; reported in `failed`
            logger.exception("settings reload: {} failed", group)
            failed.append({"group": group, "paths": paths, "error": str(exc)[:300]})
            continue
        applied.append({"group": group, "paths": paths, "detail": detail})
        for p in paths:  # the running config now really has this value
            S.set_path(new_running, p, S.get_path(new_dump, p))
    context.running_settings = new_running
    logger.info(
        "settings reload: applied {} group(s), {} need a restart, {} failed", len(applied), len(cold), len(failed)
    )
    return {"ok": not failed, "applied": applied, "failed": failed, "restart_required": cold, "unchanged": not changed}
