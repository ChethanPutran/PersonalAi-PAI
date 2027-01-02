"""Settings for the task orchestrator (the ``orchestrator:`` section): memory recall and prompt block sizes, reply
generation, the fast chat path, capability retrieval, task references and related planner options.
"""

from typing import Any, Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from pai.common.enums.llm import LLMRouteName
from pai.common.enums.planning import (
    CapabilityRetrievalMode,
    CapabilityWordRanking,
    PlanLanguage,
    PlanningStrategyName,
)
from pai.config.models.orchestration_layout import add_layout

#: The on/off switch that chose the staged strategy before `planning_strategy` existed. Read, never kept.
_OLD_STAGED_SWITCH = "staged_planning"
#: Settings whose code was removed. A saved value is ignored, because an unknown key would stop the server at start.
_REMOVED_SETTINGS = ("constrain_plan_output",)


def convert_old_settings(data: dict[str, Any]) -> dict[str, Any]:
    """``data`` (a whole configuration) without the retired ``orchestration`` settings: converted to what replaced them,
    or dropped with a warning when nothing did."""
    return _drop_removed_settings(convert_staged_switch(data))


def _drop_removed_settings(data: dict[str, Any]) -> dict[str, Any]:
    section = data.get("orchestration")
    if not isinstance(section, dict):
        return data
    removed = [key for key in _REMOVED_SETTINGS if key in section]
    if not removed:
        return data
    logger.warning("the setting(s) {} no longer exist and are ignored", [f"orchestration.{key}" for key in removed])
    return {**data, "orchestration": {key: value for key, value in section.items() if key not in removed}}


def convert_staged_switch(data: dict[str, Any]) -> dict[str, Any]:
    """``data`` (a whole configuration) with the old ``orchestration.staged_planning`` switch turned into
    ``planning_strategy``, so there is ONE setting and Settings shows what runs (ISS-0471).

    ``true`` beside ``single_shot`` (or no strategy) meant ``staged`` and still does; any other strategy already won."""
    section = data.get("orchestration")
    if not isinstance(section, dict) or _OLD_STAGED_SWITCH not in section:
        return data
    section = dict(section)
    switch = section.pop(_OLD_STAGED_SWITCH)
    on = switch if isinstance(switch, bool) else str(switch).strip().lower() in ("true", "1", "yes", "on")
    if on and section.get("planning_strategy", PlanningStrategyName.SINGLE_SHOT) == PlanningStrategyName.SINGLE_SHOT:
        section["planning_strategy"] = PlanningStrategyName.STAGED.value
    return {**data, "orchestration": section}


class OrchestratorConfig(BaseModel):
    """How a request is planned, run, checked and answered."""

    # Fields stand in the order and under the titles of the Settings page (orchestration_layout.py, checked by a test).
    # A new setting gets its place in both.
    model_config = ConfigDict(json_schema_extra=add_layout)

    # --- Planning strategy ---
    # How a goal becomes a plan (PAI-ORCH-031, planning/strategies/): single_shot = one planner call,
    # staged = plan.continue stages (the old staged_planning switch, still read by convert_staged_switch), hierarchical = an outline first, then ONE step expanded
    # and run at a time (planning/strategies/hierarchical.py; budgets below). `auto` = staged for a goal
    # whose later step depends on what an earlier one finds, else single_shot (planning/strategies/auto.py: by the goal's
    # words, no model call). Reloadable from the Settings page (group `planning`); a request already running keeps
    # the strategy it started with.
    planning_strategy: PlanningStrategyName = Field(
        default=PlanningStrategyName.AUTO,
        description="single_shot: the whole plan at once. staged: run the first part, then plan the rest from its "
        "results. hierarchical: an outline first, then one step at a time. auto: staged when a later step depends on "
        "what an earlier one finds, else single_shot.",
    )
    # What the model writes (PAI-ORCH-042, planning/script/). Reloadable (group `planning`). Scripts are the default by
    # the owner's decision of 2027-01-02 (PAI-ORCH-046 4.6); `json` goes back to the list of steps.
    plan_language: PlanLanguage = Field(
        default=PlanLanguage.SCRIPT,
        description="json: a list of steps. script: a short script that can also compute and choose from results; "
        "a goal scripts cannot do yet is still planned as json.",
    )
    plan_language_fallback: bool = Field(
        default=True,
        description="When the model writes no usable script, plan the goal as json instead. Turned off, the user is told "
        "that it could not be planned, and nothing runs.",
    )
    script_group_approvals: bool = Field(
        default=True,
        description="Ask in one question instead of once per step: for everything a script reads (folders, logs of "
        "containers; you can allow some places and not others), and for several steps of any plan that wait for your "
        "approval at the same time. Commands, keyboard and mouse always ask alone.",
    )
    script_changing_loops: bool = Field(
        default=True,
        description="A script may change something in a loop, such as deleting each old log file. Every change still "
        "asks as it does alone; more than foreach_max_items in one loop fail and none of them runs.",
    )
    script_schedules: bool = Field(
        default=True,
        description="A schedule may run a whole script, such as counting the errors of the night and telling you only "
        "when there are any. You approve it once; it then runs without a model, and what the approval does not cover "
        "fails. Turned off, scripts that are on a schedule already do not run either.",
    )
    staged_planning_max_stages: int = Field(default=2, ge=2, le=4)
    # Budgets of the `hierarchical` strategy (PAI-ORCH-031 4.3). Over any of them the plan stops cleanly and the reply
    # says what ran and what did not. Planner calls count one per outline, expansion or revision request (a call that
    # corrects its own plan may spend more model calls inside it). Reloadable (group `planning`).
    hierarchical_max_steps: int = Field(default=10, ge=3, le=20)
    hierarchical_max_tasks_per_step: int = Field(default=8, ge=1, le=20)
    hierarchical_max_total_tasks: int = Field(default=40, ge=1, le=200)
    hierarchical_max_planner_calls: int = Field(default=14, ge=2, le=60)
    # After a step whose result looks unexpected (empty, or not the declared shape) ask the planner ONCE whether the
    # rest of the outline still holds. A smooth step costs no extra call.
    hierarchical_revise: bool = Field(default=True)

    # Show the planner each tool in a short form (planning/tool_text.py) instead of every word of its manifest. The plan
    # checker is unchanged, and a refused plan is corrected with the full text.
    compact_tool_text: bool = Field(default=False)
    # --- Capability retrieval ---
    # Show the planner only the capabilities that fit the request (planning/capability_select.py): a shorter
    # prompt and a faster planning call. Any doubt, or a plan naming a capability that was not shown, re-plans
    # with the full list. Off by default (PAI-LLM-012, measured 2026-12-20 on the live planner suite with
    # deepseek-v4-flash): "keywords" took the median plan from about 2.2 s to 1.9 s but passed 25 and 30 of 32 checks,
    # against 32 of 32 with the full list, because a needed family was sometimes not shown. Revisit when it no longer
    # costs plan quality.
    capability_retrieval: bool = Field(default=False)
    # Who chooses, in this order (planning/capability_retrieval.py). "keywords": word matching, no model. "llm": a small
    # model (llm_routes.planner_capability_select) picks the families, then the tools of each large family; keywords
    # when it fails or takes too long. "hybrid": keywords, the model only when they cannot tell. "rag": the closest
    # families by meaning (the memory embedding model). "rag_keywords" / "rag_llm_keywords": rag narrows the list, then
    # the others choose from it. "tools": words and meaning together, tool by tool, with the tools those are used with
    # (planning/tool_pick.py); the shortest list, no model. When nobody can tell, the narrowed list (or everything) is shown.
    capability_retrieval_mode: CapabilityRetrievalMode = Field(default=CapabilityRetrievalMode.KEYWORDS)
    # How word matching scores a tool wherever keywords are used: "weighted" or "bm25".
    capability_keyword_ranking: CapabilityWordRanking = Field(default=CapabilityWordRanking.WEIGHTED)
    capability_retrieval_families: int = Field(default=4, ge=1, le=12)
    # How many tool families rag keeps for the whole request (each part of it adds a third of that). It is a filter:
    # fewer than about 14 hides needed tools.
    capability_rag_families: int = Field(default=14, ge=2, le=60)
    # For looking a request up. The first one after a start may find the index unbuilt; it is then passed over.
    capability_rag_timeout_seconds: float = Field(default=2.0, gt=0)
    # Deprecated: the selector uses llm_routes.planner_capability_select. A value here names a route to use instead.
    capability_selector_route: LLMRouteName | None = Field(default=None)
    # For the model's whole choice (up to two rounds of calls), not per call.
    capability_selector_timeout_seconds: float = Field(default=4.0, gt=0.2)
    # Search the tools that were not shown (PAI-ORCH-041). Both do nothing while capability_retrieval is off.
    tool_search_on_refusal: bool = Field(
        default=False, description='Before an "I can\'t" is believed, search the tools the planner was not shown'
    )
    tool_search_by_planner: bool = Field(
        default=False, description="A JSON plan may ask for tools that were not shown; scripts always can"
    )
    tool_search_limit: int = Field(default=5, ge=1, le=20, description="Tools added per search")
    tool_search_max_asks: int = Field(default=2, ge=1, le=5, description="Searches by the planner per plan")

    # --- Plan output and checks ---
    # Constrained decoding for the planner: its JSON answer may only name a capability id it was shown
    # (planning/plan_schema.py), so a long plan cannot contain an invented id. Used only for a provider known to
    # support a JSON-schema `response_format` (the `local` provider, vLLM); anywhere else, and if the server refuses
    # the parameter, the call runs unconstrained. Off by default.
    constrain_capability_ids: bool = Field(default=False)
    # PAI-ORCH-035 phase C: for a multi-part goal, one small model call (route `chat`, beside the first planner call, hard
    # timeout) lists what the user asked for; code maps each part to the plan's steps and asks the planner for ONE
    # correction when a part has no step. The outcome check then judges each part. A wrong checklist costs at most one
    # extra planner call; it never blocks a plan. Off by default until measured.
    requirement_checklist: bool = Field(default=False)
    # PAI-ORCH-035 plan check: after the plan is verified, a small model reads the goal (and checklist) and the plan and
    # answers with CLOSED problem codes (a missing step, a wrong target, a wrong order, an extra step); code turns them
    # into fixed-wording corrections (at most one re-plan, shared with the other coverage gaps). Multi-part goals only.
    # The model's own words never reach the planner. Off by default.
    plan_check_llm: bool = Field(default=False)

    # --- Passing results between steps ---
    # Let a plan pass one task's output to a later task as a parameter ({"$ref": {"task": ..., "path": ...}}; see
    # planning/references.py and design_docs/01_orchestration/dag_planner/task_references_design.md). Inline values only (text, json, numbers, lists);
    # never into shell/input/transfer/agent/schedule/watch capabilities or device-choosing parameters. On by default
    # (owner's decision, 2027-01-02). Scripts pass values on without it; this is for plans written as json.
    task_references: bool = Field(default=True)
    # With task_references on: a value that came from content someone else wrote (web page, file, e-mail...) forces a
    # fresh once-only approval when it reaches an action that asks for approval (planning/taint.py). Leave it on.
    task_reference_taint: bool = Field(default=True)
    # With task_references on: when a task that takes a file from an earlier task runs on another device than the one
    # that made it, copy the file there through the transfer relay first (the user approves the copy like any
    # transfer.send). Off = such a task fails with reference_needs_transfer. Off by default.
    task_reference_file_staging: bool = Field(default=False)
    # With task_references on: a task may run once per item of an earlier task's list (`foreach`, `$item`, results
    # read with `"aggregate": "collect"`; planning/foreach.py, design PAI-ORCH-006 phase A). Only read-only
    # capabilities that never ask first can fan out; the caps are security settings (security.authorization.foreach_*).
    # Off by default; restart to apply.
    task_foreach: bool = Field(default=False)

    # --- Fast chat ---
    # Skip the planner LLM call for plain conversation (rules, then a tiny classifier call on the fast chat
    # model); anything that might need a tool still goes through the planner. See orchestration/fast_route.py.
    fast_chat_path: bool = Field(default=True)
    fast_route_timeout_seconds: float = Field(default=2.5, gt=0.2)
    # When the rules cannot tell chat from action and the classifier call is needed, plan AT THE SAME TIME instead of
    # after it (PAI-ORCH-036): the classifier's 2 to 2.5 s no longer delays every such request. A CHAT answer throws the
    # plan away (one wasted planner call) and its events are never published. Off = the old order (classify, then plan).
    speculative_planning: bool = Field(default=True)

    # --- Running steps ---
    # How many plan steps ONE user may have running at once across all their runs (chat, schedules, agents). Each run
    # is already capped at 4 steps, but several runs of one user could pile any number onto the devices and the model.
    # A step over the cap waits its turn. 0 = no limit (the old behaviour). Takes effect at startup.
    max_parallel_steps_per_user: int = Field(default=0, ge=0, le=64)
    # Steps of one plan that touch the same file (a write and a read, two writes, a delete under a directory another step
    # reads) run in the order the planner listed them instead of racing: an ordering edge is added from the earlier
    # step to the later one (planning/resources.py, PAI-ORCH-026). Steps that only read, or touch different things,
    # still run in parallel. On by default since 2026-12-15 (ISS-0330): without it only the planner's own `depends_on`
    # kept such steps apart. An ordered step is skipped when the step it waits for fails, like any `depends_on`.
    resource_locks: bool = Field(default=True)
    # Resource-aware routing (design_docs/01_orchestration/resource_aware_routing.md). "shadow": when two or more devices
    # could run a capability, score them from their reported CPU/memory/battery/network and RECORD what the scorer would
    # pick next to the router's pick (trace + GET /system/routing/shadow); routing itself is never changed. "on": the same,
    # and on a free choice (two or more devices, none pinned) the scorer's pick replaces the router's when it has fresh data
    # and scores clearly better (resource_scoring.ACT_MARGIN); a capability that declares needsGpu also weighs the GPUs. It
    # never excludes a device and never leaves the offered targets. "off": nothing. Restart to apply.
    resource_routing: Literal["off", "shadow", "on"] = Field(default="off")
    # What a NEW message in a session does while an earlier goal of the same session is still running
    # (orchestration/session_runs.py). allow = start its own run at once (the old behaviour). amend = if the earlier goal
    # is still being planned, replace it and plan both messages together; if it is already acting, wait for it
    # (at most busy_session_wait_seconds, then go ahead). Off (allow) by default.
    busy_session_policy: Literal["allow", "amend"] = Field(default="allow")
    busy_session_wait_seconds: float = Field(default=120.0, ge=1.0, le=1800.0)

    # --- Results and failures ---
    # After the last stage, check every step's result against its declared contract before the reply is written
    # (orchestration/outcome_check.py, PAI-ORCH-035 phase A): a step that completed but changed nothing (0 bytes written)
    # is reported as not done, an empty search as "nothing found", and `goal_met` goes on plan.completed. Code only, no
    # model call; the reply prompt changes only when something is not done or found nothing. It never re-runs anything.
    outcome_check: bool = Field(default=True)
    # PAI-ORCH-035 phase D: for a requirement the code evidence cannot judge (`unchecked`), a small model reads the bounded,
    # boundary-wrapped step outputs and answers done / not_done / unsure from a closed set; it can never override a code
    # `not_done` and `unsure` or any failure keeps `unchecked`. It only changes what the reply says. Off by default.
    outcome_check_judge: bool = Field(default=False)
    # When steps of a plan failed because of their OWN call (wrong input, something missing, a result that broke the
    # capability's postconditions) and nothing else, ask the planner to replace the failed part, keeping what worked
    # (planning/recovery.py). Never for a permission denial, a timeout or a transient error. On by default
    # (the owner's decision, PAI-ORCH-046, 4.8). Reloadable (group `planning`).
    replan_on_failure: bool = Field(default=True)
    replan_max_attempts: int = Field(default=1, ge=1, le=3)
    # Explore, then act (planning/explore.py, PAI-ORCH-038): when only READING steps failed because of their own call (a
    # wrong path, a folder read as a file), a command ended with an error or a file to open is not there, look around step by step with read-only tools, then answer or plan the rest
    # from what was found. A request whose steps work costs nothing extra. At most once per request; works without
    # replan_on_failure. On by default (owner's decision). Reloadable (group `planning`).
    explore_on_failure: bool = Field(
        default=True,
        description="When a step that only reads failed because of its own call, look around with read-only tools "
        "instead of guessing again, then answer or plan the rest from what was found.",
    )
    explore_max_steps: int = Field(default=8, ge=2, le=20, description="Most model answers in one exploration.")
    explore_max_seconds: float = Field(
        default=60.0, ge=10.0, le=600.0, description="Working time of one exploration; waiting for your approval is free."
    )
    explore_max_prompt_tokens: int = Field(
        default=60_000, ge=5_000, le=500_000, description="Estimated prompt tokens of one exploration, all calls together."
    )
    # Step repair (planning/step_repair.py, PAI-ORCH-039): a step that failed on a wrong value of its own call is corrected
    # while the plan runs, so the steps that depend on it go on. Off by default until measured. Reloadable (`planning`).
    step_repair: bool = Field(
        default=False,
        description="When a step fails because of a wrong value, look it up with read-only tools and run the step again, "
        "corrected, while the plan is still running. Steps that are risky or destructive are left alone.",
    )
    step_repair_max_tries: int = Field(default=3, ge=1, le=5, description="Most corrected calls of one step.")
    step_repair_max_answers: int = Field(default=6, ge=1, le=12, description="Most model answers for one step.")
    step_repair_max_seconds: float = Field(
        default=60.0, ge=5.0, le=600.0, description="Working time per request; waiting for your approval is free."
    )
    step_repair_max_steps: int = Field(default=3, ge=1, le=10, description="Most steps repaired in one request.")
    # When a plan needed correcting and the corrected plan then worked, keep the kind of mistake (a code from a closed
    # set, never text) with the goal's procedure and warn the planner next time (planning/lessons.py). Off by default.
    plan_lessons: bool = Field(default=False)
    # "try again" right after a request that failed for a reason that was not the plan's (a timeout, a lost device, a
    # rate limit...) reruns the SAME plan: completed steps are reused, only the failed and unrun ones run again, each
    # authorized and confirmed as new (orchestration/retry_request.py, PAI-ORCH-035 phase B). A plan that was the problem
    # is planned again; a permission denial is only explained until the user says yes. Off by default.
    retry_without_replan: bool = Field(default=False)
    # How old (minutes since it ended) the failed request of the same chat session may be for "try again" to rerun it.
    retry_window_minutes: int = Field(default=60, ge=1, le=1440)
    # After a restart, resume plans the restart interrupted without waiting for the user (PAI-ORCH-025 5.3). Only plans of
    # a typed/tapped request that were interrupted once, are younger than auto_resume_max_age_minutes, whose user is under
    # their usage limit and that have no remaining step declared `irreversible`. Approvals are NOT carried over: every
    # step still asks as for a new request. At most auto_resume_max_per_start plans per start. Off by default.
    auto_resume_interrupted: bool = Field(default=False)
    auto_resume_max_age_minutes: int = Field(default=30, ge=1, le=1440)
    auto_resume_max_per_start: int = Field(default=5, ge=1, le=50)

    # --- Replies and memory ---
    chat_reply_max_tokens: int = Field(default=800)
    chat_reply_temperature: float = Field(default=0.7)
    memory_recall_limit: int = Field(default=5)
    memory_block_max_size: int = Field(default=800)
    tool_summary_block_max_size: int = Field(default=4000)

    # --- Tracing ---
    goal_tokens_trace_size: int = Field(default=200)
    prompt_trace_max_size: int = Field(default=800)

    # --- No effect ---
    # NOT READ ANYWHERE (kept only so existing config files and saved settings still load). Use instead:
    #   max_concurrent_tasks -> executor.max_concurrent_tasks, task_timeout_seconds -> the capability's timeoutSeconds
    #   (manifest) or the plan's per-task timeout, retries -> tasks.retry_attempts / tasks.retry_delay.
    max_concurrent_tasks: int = Field(default=5, description="No effect. Use executor.max_concurrent_tasks.")
    task_timeout_seconds: int = Field(
        default=300, description="No effect. A task's timeout comes from its capability (timeoutSeconds) or its plan."
    )
    enable_task_retry: bool = Field(
        default=True, description="No effect. Set tasks.retry_attempts to 0 to turn retries off."
    )
    retry_delay_seconds: int = Field(default=10, description="No effect. Use tasks.retry_delay.")
    max_task_retries: int = Field(default=3, description="No effect. Use tasks.retry_attempts.")
    enable_reflection: bool = Field(default=True, description="No effect: nothing reflects on a finished task yet.")
