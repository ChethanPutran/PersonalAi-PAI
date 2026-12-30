"""How the Settings page shows the ``orchestration`` section: its sub-groups, and which settings appear only while
another one makes them matter (a strategy's own limits only while that strategy can run).

It changes the page, never the meaning or the path of a setting. ``tests/config/test_orchestration_layout.py`` fails when
a new setting is in no group.
"""

from typing import Any

from pydantic import BaseModel

from pai.common.enums.planning import CapabilityRetrievalMode as Mode
from pai.common.enums.planning import PlanningStrategyName as Strategy

SECTION = "orchestration"


class SettingsGroup(BaseModel):
    """One titled block of settings on the page."""

    label: str
    description: str
    fields: tuple[str, ...]


GROUPS: tuple[SettingsGroup, ...] = (
    SettingsGroup(
        label="Planning strategy",
        description="How a goal becomes a plan. auto picks staged or single_shot for each request, never hierarchical.",
        fields=(
            "planning_strategy",
            "staged_planning_max_stages",
            "hierarchical_max_steps",
            "hierarchical_max_tasks_per_step",
            "hierarchical_max_total_tasks",
            "hierarchical_max_planner_calls",
            "hierarchical_revise",
        ),
    ),
    SettingsGroup(
        label="Tool selection",
        description="Which tools the planner is shown. Off: all of them.",
        fields=(
            "capability_retrieval",
            "capability_retrieval_mode",
            "capability_keyword_ranking",
            "capability_retrieval_families",
            "capability_rag_families",
            "capability_rag_timeout_seconds",
            "capability_selector_route",
            "capability_selector_timeout_seconds",
        ),
    ),
    SettingsGroup(
        label="Plan output and checks",
        description="What the planner may write, and how its plan is checked before it runs.",
        fields=("constrain_capability_ids", "constrain_plan_output", "requirement_checklist", "plan_check_llm"),
    ),
    SettingsGroup(
        label="Passing results between steps",
        description="Whether a step may use what an earlier step returned.",
        fields=("task_references", "task_reference_taint", "task_reference_file_staging", "task_foreach"),
    ),
    SettingsGroup(
        label="Fast chat",
        description="Answer plain conversation without planning.",
        fields=("fast_chat_path", "fast_route_timeout_seconds", "speculative_planning"),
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
            "replan_on_failure",
            "replan_max_attempts",
            "explore_on_failure",
            "explore_max_steps",
            "explore_max_seconds",
            "explore_max_prompt_tokens",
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

_KEYWORD_MODES = tuple(m for m in Mode if m is not Mode.RAG)
_RAG_MODES = (Mode.RAG, Mode.RAG_KEYWORDS, Mode.RAG_LLM_KEYWORDS)
_MODEL_MODES = (Mode.LLM, Mode.HYBRID, Mode.RAG_LLM_KEYWORDS)

#: setting -> (the setting that decides, the values with which it matters). A hidden decider hides what depends on it.
SHOWN_WHEN: dict[str, tuple[str, tuple[Any, ...]]] = {
    "staged_planning_max_stages": ("planning_strategy", (Strategy.STAGED, Strategy.AUTO)),
    "hierarchical_max_steps": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "hierarchical_max_tasks_per_step": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "hierarchical_max_total_tasks": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "hierarchical_max_planner_calls": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "hierarchical_revise": ("planning_strategy", (Strategy.HIERARCHICAL,)),
    "capability_retrieval_mode": ("capability_retrieval", (True,)),
    "capability_keyword_ranking": ("capability_retrieval_mode", _KEYWORD_MODES),
    "capability_retrieval_families": ("capability_retrieval_mode", _KEYWORD_MODES),
    "capability_rag_families": ("capability_retrieval_mode", _RAG_MODES),
    "capability_rag_timeout_seconds": ("capability_retrieval_mode", _RAG_MODES),
    "capability_selector_route": ("capability_retrieval_mode", _MODEL_MODES),
    "capability_selector_timeout_seconds": ("capability_retrieval_mode", _MODEL_MODES),
    "task_reference_taint": ("task_references", (True,)),
    "task_reference_file_staging": ("task_references", (True,)),
    "task_foreach": ("task_references", (True,)),
    "fast_route_timeout_seconds": ("fast_chat_path", (True,)),
    "speculative_planning": ("fast_chat_path", (True,)),
    "busy_session_wait_seconds": ("busy_session_policy", ("amend",)),
    "outcome_check_judge": ("outcome_check", (True,)),
    "replan_max_attempts": ("replan_on_failure", (True,)),
    "explore_max_steps": ("explore_on_failure", (True,)),
    "explore_max_seconds": ("explore_on_failure", (True,)),
    "explore_max_prompt_tokens": ("explore_on_failure", (True,)),
    "retry_window_minutes": ("retry_without_replan", (True,)),
    "auto_resume_max_age_minutes": ("auto_resume_interrupted", (True,)),
    "auto_resume_max_per_start": ("auto_resume_interrupted", (True,)),
}


def add_layout(schema: dict[str, Any]) -> None:
    """Put the groups (``x-groups``) and conditions (``x-visible-when``) into the section's JSON schema."""
    schema["x-groups"] = [g.model_dump(mode="json") for g in GROUPS]
    for name, (decider, values) in SHOWN_WHEN.items():
        shown = [v if isinstance(v, bool) else str(v) for v in values]
        schema["properties"][name]["x-visible-when"] = [{"path": f"{SECTION}.{decider}", "in": shown}]
