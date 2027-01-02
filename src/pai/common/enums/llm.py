"""Enums naming the supported LLM providers and models."""

from __future__ import annotations

from collections.abc import Collection
from enum import StrEnum


class LLMProviderName(StrEnum):
    """Enumeration of supported LLM providers."""

    OPENAI = "openai"
    GEMINI = "gemini"
    OPENROUTER = "openrouter"
    AIROUTER = "airouter"
    KIMI = "kimi"
    LOCAL = "local"


class LLMRouteName(StrEnum):
    """Every route a model call in PAI goes through (design PAI-LLM-011). Each one is configured in ``llm_routes`` with its
    own provider + model (config/config.yaml holds a default for every member); a call never names a route as a literal.

    Underscores, not dots: the admin Settings editor addresses settings by dotted path (``llm_routes.<name>``).
    Descriptions, groups and the tool requirement live in ``pai.llm.routes.ROUTE_SPECS``.
    """

    DEFAULT = "default"
    PLANNER = "planner"
    PLANNER_CORRECTION = "planner_correction"
    PLANNER_NEXT_STAGE = "planner_next_stage"
    PLANNER_RECOVERY = "planner_recovery"
    PLANNER_EXPLORE = "planner_explore"
    PLANNER_STEP_REPAIR = "planner_step_repair"
    PLANNER_OUTLINE = "planner_outline"
    PLANNER_EXPAND = "planner_expand"
    PLANNER_SCRIPT = "planner_script"
    PLANNER_CAPABILITY_SELECT = "planner_capability_select"
    SKILL_DRAFT = "skill_draft"
    CHAT = "chat"
    CHAT_ROUTER = "chat_router"
    CHAT_SUMMARY = "chat_summary"
    MEMORY_EXTRACT = "memory_extract"
    AGENT = "agent"
    VISION = "vision"
    TOOL_TEXT = "tool_text"
    TOOL_REASON = "tool_reason"
    ADMIN_AI = "admin_ai"
    ADMIN_CODE_REVIEW = "admin_code_review"


class ReasoningEffort(StrEnum):
    """How long a model may think before it answers (the extent of hidden reasoning), per role.

    ``none`` turns reasoning off. The others are increasing budgets: ``minimal``/``low`` = short, ``medium``,
    ``high`` = longer. A gateway provider takes the value as ``reasoning_effort`` (only values the model lists in
    models.yaml); a local server only has an on/off switch, so every level but ``none`` means "think".
    """

    NONE = "none"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @classmethod
    def closest_accepted(cls, wanted: str, accepted: Collection[str]) -> ReasoningEffort | None:
        """The level to send for ``wanted`` to a model that takes only ``accepted``: the highest accepted one that is
        not above it, else the lowest accepted one. None = the model lists no level (or ``wanted`` is not a level).

        Sending nothing instead would leave the model on its own default, which for most models is thinking: a role
        set to a short think then thought for thousands of tokens (ISS-0489)."""
        levels = list(cls)  # declared from no thinking to the longest
        usable = [level for level in levels if level.value in accepted]
        if not usable or wanted not in levels:
            return None
        ceiling = levels.index(cls(wanted))
        return next((level for level in reversed(usable) if levels.index(level) <= ceiling), usable[0])


class LLMModel(StrEnum):
    """Enumeration of supported LLM models."""

    GEMINI_3_5_FLASH = "gemini-3.5-flash"
    GEMINI_4_0 = "gemini-4.0"
    GPT_3_5_TURBO = "gpt-3.5-turbo"
    GPT_4 = "gpt-4"
    GPT_4_32K = "gpt-4-32k"
    LOCAL_MODEL = "local-model"
    OPENROUTER_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"

    @classmethod
    def _missing_(cls, value: object) -> LLMModel | None:
        """Gateways (OpenRouter, AIRouter) serve hundreds of models that change weekly, so any non-empty
        model id is accepted and behaves like a member: a real str whose `.value`/`.name`/str()/f-string/JSON
        form is the id itself (equal to, and hashing like, the plain string)."""
        if isinstance(value, str) and value.strip():
            return _dynamic_model(cls, value.strip())
        return None


_DYNAMIC: dict[str, LLMModel] = {}


def _dynamic_model(cls: type[LLMModel], value: str) -> LLMModel:
    member = _DYNAMIC.get(value)
    if member is None:
        member = str.__new__(cls, value)
        member._name_, member._value_ = value, value
        _DYNAMIC[value] = member
    return member
