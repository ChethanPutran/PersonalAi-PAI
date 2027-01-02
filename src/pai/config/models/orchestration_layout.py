"""How the Settings page shows the ``orchestration`` section: its sub-groups, and which settings appear only while
another one makes them matter (a strategy's own limits only while that strategy can run).

A group may also hold settings of other sections about the same thing (the thinking level of the model that picks the
tools is in ``llm_reasoning``): they are named by their whole path and shown here instead of there. What cannot be moved
(one route of the ``llm_routes`` table) is a link.

It changes the page, never the meaning or the path of a setting. ``tests/config/test_orchestration_layout.py`` fails when
a new setting is in no group.
"""

from typing import Any

from pydantic import BaseModel

from pai.common.enums.planning import CapabilityRetrievalMode as Mode
from pai.common.enums.planning import PlanningStrategyName as Strategy

SECTION = "orchestration"


class SettingsLink(BaseModel):
    """A pointer from a group to a section that holds something the group cannot show itself."""

    section: str
    text: str


class SettingsGroup(BaseModel):
    """One titled block of settings on the page. A field with a dot is the whole path of another section's setting."""

    label: str
    description: str
    fields: tuple[str, ...]
    links: tuple[SettingsLink, ...] = ()


GROUPS: tuple[SettingsGroup, ...] = (
    SettingsGroup(
        label="Planning strategy",
        description="How a goal becomes a plan. auto picks staged or single_shot for each request, never hierarchical.",
        fields=(
            "planning_strategy",
            "plan_language",
            "plan_language_fallback",
            "security.authorization.script_max_loops",
            "security.authorization.script_max_calls",
            "script_group_approvals",
            "script_changing_loops",
            "script_schedules",
            "staged_planning_max_stages",
            "hierarchical_max_steps",
            "hierarchical_max_tasks_per_step",
            "hierarchical_max_total_tasks",
            "hierarchical_max_planner_calls",
            "hierarchical_revise",
            "llm_reasoning.planner",
            "llm_reasoning.planner_correction",
            "llm_reasoning.planner_next_stage",
            "llm_reasoning.planner_outline",
            "llm_reasoning.planner_expand",
        ),
        links=(SettingsLink(section="llm_routes", text="Models that plan: the planner routes"),),
    ),
    SettingsGroup(
        label="Capability retrieval",
        description="Which tools the planner is shown. Off: all of them.",
        fields=(
            "compact_tool_text",
            "capability_retrieval",
            "capability_retrieval_mode",
            "capability_keyword_ranking",
            "capability_retrieval_families",
            "capability_rag_families",
            "capability_rag_timeout_seconds",
            "capability_selector_route",
            "capability_selector_timeout_seconds",
            "tool_search_on_refusal",
            "tool_search_by_planner",
            "tool_search_limit",
            "tool_search_max_asks",
            "llm_reasoning.planner_capability_select",
        ),
        links=(SettingsLink(section="llm_routes", text="Model that picks the tools: planner_capability_select"),),
    ),
    SettingsGroup(
        label="Plan output and checks",
        description="What the planner may write, and how its plan is checked before it runs.",
        fields=("constrain_capability_ids", "requirement_checklist", "plan_check_llm"),
    ),
    SettingsGroup(
        label="Passing results between steps",
        description="Whether a step may use what an earlier step returned.",
        fields=(
            "task_references",
            "task_reference_taint",
            "task_reference_file_staging",
            "task_foreach",
            "security.authorization.foreach_max_items",
            "security.authorization.foreach_max_concurrency",
            "security.authorization.foreach_max_per_plan",
        ),
    ),
    SettingsGroup(
        label="Fast chat",
        description="Answer plain conversation without planning.",
        fields=("fast_chat_path", "fast_route_timeout_seconds", "speculative_planning", "llm_reasoning.chat_router"),
        links=(SettingsLink(section="llm_routes", text="Model that decides chat or action: chat_router"),),
    ),
    SettingsGroup(
        label="Running steps",
        description="What may run at the same time, and where.",
        fields=(
            "max_parallel_steps_per_user",
            "resource_locks",
            "resource_routing",
            "busy_session_policy",
            "busy_session_wait_seconds",
        ),
    ),
    SettingsGroup(
        label="Results and failures",
        description="Checking what was done, trying again, and resuming after a restart.",
        fields=(
            "outcome_check",
            "outcome_check_judge",
            "tasks.retry_attempts",
            "tasks.retry_delay",
            "replan_on_failure",
            "replan_max_attempts",
            "llm_reasoning.planner_recovery",
            "explore_on_failure",
            "explore_max_steps",
            "explore_max_seconds",
            "explore_max_prompt_tokens",
            "llm_reasoning.planner_explore",
            "step_repair",
            "step_repair_max_tries",
            "step_repair_max_answers",
            "step_repair_max_seconds",
            "step_repair_max_steps",
            "llm_reasoning.planner_step_repair",
            "plan_lessons",
            "retry_without_replan",
            "retry_window_minutes",
            "auto_resume_interrupted",
            "auto_resume_max_age_minutes",
            "auto_resume_max_per_start",
        ),
    ),
    SettingsGroup(
        label="Replies and memory",
        description="The final reply, and how much memory and tool output goes into it.",
        fields=(
            "chat_reply_max_tokens",
            "chat_reply_temperature",
            "memory_recall_limit",
            "memory_block_max_size",
            "tool_summary_block_max_size",
        ),
    ),
    SettingsGroup(
        label="Tracing",
        description="How much text is kept in traces.",
        fields=("goal_tokens_trace_size", "prompt_trace_max_size"),
    ),
    SettingsGroup(
        label="No effect",
        description="Nothing reads these. They are kept so old configuration files still load.",
        fields=(
            "max_concurrent_tasks",
            "task_timeout_seconds",
            "enable_task_retry",
            "retry_delay_seconds",
            "max_task_retries",
            "enable_reflection",
        ),
    ),
)

_KEYWORD_MODES = tuple(m for m in Mode if m not in (Mode.RAG, Mode.TOOLS))
_RAG_MODES = (Mode.RAG, Mode.RAG_KEYWORDS, Mode.RAG_LLM_KEYWORDS)
_MODEL_MODES = (Mode.LLM, Mode.HYBRID, Mode.RAG_LLM_KEYWORDS)

#: setting -> (the orchestration setting that decides, the values with which it matters). A hidden decider hides what depends on it.
SHOWN_WHEN: dict[str, tuple[str, tuple[Any, ...]]] = {
    "staged_planning_max_stages": ("planning_strategy", (Strategy.STAGED, Strategy.AUTO)),
    "hierarchical_max_steps": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "hierarchical_max_tasks_per_step": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "hierarchical_max_total_tasks": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "hierarchical_max_planner_calls": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "hierarchical_revise": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "llm_reasoning.planner_next_stage": ("planning_strategy", (Strategy.STAGED, Strategy.AUTO)),
    "llm_reasoning.planner_outline": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "llm_reasoning.planner_expand": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "capability_retrieval_mode": ("capability_retrieval", (True,)),
    "tool_search_on_refusal": ("capability_retrieval", (True,)),
    "tool_search_by_planner": ("capability_retrieval", (True,)),
    "tool_search_limit": ("capability_retrieval", (True,)),
    "tool_search_max_asks": ("capability_retrieval", (True,)),
    "capability_keyword_ranking": ("capability_retrieval_mode", _KEYWORD_MODES),
    "capability_retrieval_families": ("capability_retrieval_mode", _KEYWORD_MODES),
    "capability_rag_families": ("capability_retrieval_mode", _RAG_MODES),
    "capability_rag_timeout_seconds": ("capability_retrieval_mode", (*_RAG_MODES, Mode.TOOLS)),
    "capability_selector_route": ("capability_retrieval_mode", _MODEL_MODES),
    "capability_selector_timeout_seconds": ("capability_retrieval_mode", _MODEL_MODES),
    "llm_reasoning.planner_capability_select": ("capability_retrieval_mode", _MODEL_MODES),
    "task_reference_taint": ("task_references", (True,)),
    "task_reference_file_staging": ("task_references", (True,)),
    "task_foreach": ("task_references", (True,)),
    "security.authorization.foreach_max_items": ("task_foreach", (True,)),
    "security.authorization.foreach_max_concurrency": ("task_foreach", (True,)),
    "security.authorization.foreach_max_per_plan": ("task_foreach", (True,)),
    "security.authorization.script_max_loops": ("plan_language", ("script",)),
    "security.authorization.script_max_calls": ("plan_language", ("script",)),
    "plan_language_fallback": ("plan_language", ("script",)),
    "script_changing_loops": ("plan_language", ("script",)),
    "script_schedules": ("plan_language", ("script",)),
    "llm_reasoning.chat_router": ("fast_chat_path", (True,)),
    "fast_route_timeout_seconds": ("fast_chat_path", (True,)),
    "speculative_planning": ("fast_chat_path", (True,)),
    "busy_session_wait_seconds": ("busy_session_policy", ("amend",)),
    "outcome_check_judge": ("outcome_check", (True,)),
    "replan_max_attempts": ("replan_on_failure", (True,)),
    "llm_reasoning.planner_recovery": ("replan_on_failure", (True,)),
    "llm_reasoning.planner_explore": ("explore_on_failure", (True,)),
    "explore_max_steps": ("explore_on_failure", (True,)),
    "explore_max_seconds": ("explore_on_failure", (True,)),
    "explore_max_prompt_tokens": ("explore_on_failure", (True,)),
    "llm_reasoning.planner_step_repair": ("step_repair", (True,)),
    "step_repair_max_tries": ("step_repair", (True,)),
    "step_repair_max_answers": ("step_repair", (True,)),
    "step_repair_max_seconds": ("step_repair", (True,)),
    "step_repair_max_steps": ("step_repair", (True,)),
    "retry_window_minutes": ("retry_without_replan", (True,)),
    "auto_resume_max_age_minutes": ("auto_resume_interrupted", (True,)),
    "auto_resume_max_per_start": ("auto_resume_interrupted", (True,)),
}


def is_borrowed(name: str) -> bool:
    """True for a setting of another section (a whole path), shown in an orchestration group."""
    return "." in name


def add_layout(schema: dict[str, Any]) -> None:
    """Put the groups (``x-groups``) and conditions (``x-visible-when``) into the section's JSON schema.

    A borrowed setting's condition travels with its group (``visible_when``): its own section's schema is not touched."""
    conditions = {
        name: [{"path": f"{SECTION}.{decider}", "in": [v if isinstance(v, bool) else str(v) for v in values]}]
        for name, (decider, values) in SHOWN_WHEN.items()
    }
    schema["x-groups"] = [
        {
            **g.model_dump(mode="json"),
            "visible_when": {n: conditions[n] for n in g.fields if is_borrowed(n) and n in conditions},
        }
        for g in GROUPS
    ]
    for name, condition in conditions.items():
        if not is_borrowed(name):
            schema["properties"][name]["x-visible-when"] = condition
