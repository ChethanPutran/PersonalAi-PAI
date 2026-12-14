"""Settings for LLM providers, model prices, context limits and cost tracking. Which models exist and what they
cost is registered in config/models.yaml (see model_registry.py).
"""

from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from pai.common.enums.llm import LLMModel, LLMProviderName, ReasoningEffort


class ModelPrice(BaseModel):
    """USD per million tokens. Input (prompt) and output (completion) are priced separately."""

    input_per_million: float = Field(default=0.0, ge=0)
    output_per_million: float = Field(default=0.0, ge=0)


_EFFORT_HELP = (
    "How long the model may think before it answers: none = off (fastest), minimal / low = a short think, "
    "medium = a normal think, high = a long think (slowest, most careful). Empty = the model's own default. "
    "A model only takes the values listed for it in config/models.yaml (reasoning_efforts); a local server "
    "(vLLM) has only on/off, so every level but none means on. Applied live by Reload system."
)


class LLMReasoningConfig(BaseModel):
    """Per-role reasoning level (design PAI-LLM-010). Planning wants to think; chat replies want speed.

    Role names are the ``llm_routes`` roles. A role left empty keeps the model's own default (for a local server:
    the global ``llm_provider.thinking``). Other role names are accepted (a custom route) and checked the same way.
    """

    model_config = ConfigDict(extra="allow")

    planner: ReasoningEffort | None = Field(
        default=None, description="Planning (goal to task plan, strict JSON). " + _EFFORT_HELP
    )
    chat: ReasoningEffort | None = Field(
        default=None, description="Chat replies, voice and the fast router (latency matters). " + _EFFORT_HELP
    )
    agent: ReasoningEffort | None = Field(default=None, description="Long-running ReAct agents. " + _EFFORT_HELP)
    admin_ai: ReasoningEffort | None = Field(
        default=None, description="The admin panel's troubleshooting AI. " + _EFFORT_HELP
    )
    vision: ReasoningEffort | None = Field(default=None, description="Image description. " + _EFFORT_HELP)

    @model_validator(mode="after")
    def _check_custom_roles(self) -> "LLMReasoningConfig":
        """A custom role's value must be a level too: a typo is an error, not a silently ignored setting."""
        for value in (self.model_extra or {}).values():
            if value is not None:
                ReasoningEffort(value)  # ValueError names the allowed values
        return self

    def as_map(self) -> dict[str, str]:
        """role -> level for every role that has one (the shape the router and the registry check take)."""
        named = {name: getattr(self, name) for name in type(self).model_fields}
        return {role: str(ReasoningEffort(v)) for role, v in {**named, **(self.model_extra or {})}.items() if v}


class LLMCostConfig(BaseModel):
    """Where token/cost totals are kept."""

    track: bool = True
    # JSONL ledger (one line per call) so totals survive restarts; null = in-memory only.
    ledger_path: str | None = "./data/llm_usage.jsonl"
    # Starting balance in USD, to show how many credits remain (informational; nothing is blocked).
    # The admin panel can set a balance at runtime, which replaces this until cleared.
    initial_credits_usd: float | None = Field(default=None, ge=0)
    credits_path: str | None = "./data/llm_credits.json"
    # Monthly LLM spend limit in USD for an account that has no limit of its own (an admin sets those per account).
    # null = unlimited. At the limit, new LLM calls for that user are refused until next month or a higher limit.
    default_user_limit_usd: float | None = Field(default=None, ge=0)


class LLMContextConfig(BaseModel):
    """Token budget (design PAI-LLM-009): a prompt plus its output must fit the model's context window."""

    enforce: bool = Field(
        default=True,
        description="Refuse a prompt that leaves no room for an answer and lower max_tokens to what fits. false = only record it in the trace.",
    )
    margin_tokens: int = Field(
        default=256,
        ge=0,
        description="Safety margin (the estimate runs low on code and JSON); at least 3% of the window is used when larger.",
    )
    min_output_tokens: int = Field(
        default=256, ge=1, description="Below this many tokens left for the answer, the prompt is too large."
    )
    windows: dict[str, int] = Field(
        default_factory=dict,
        description="Context window in tokens per model id, as the model server really runs it (wins over models.yaml context_length), e.g. a vLLM --max-model-len.",
    )


class LLMProviderConfig(BaseModel):
    """LLM Provider configuration."""

    provider: LLMProviderName = Field(default=LLMProviderName.OPENROUTER)
    # `model` is accepted too: config.yaml says `model:`, which used to be silently ignored.
    model_name: LLMModel = Field(
        default=LLMModel.OPENROUTER_MODEL,
        validation_alias=AliasChoices("model_name", "model"),
        # any gateway model id is accepted (see LLMModel): the admin UI shows suggestions, not a closed list
        json_schema_extra={"x-open-enum": True},
    )
    api_key: str | None = Field(default=None)
    api_url: str | None = Field(default=None)
    base_url: str | None = Field(default=None)
    local_model_path: str | None = Field(default=None)
    # Local provider only (vLLM / SGLang). Qwen3-style models "think" before answering: slow, and it can use up max_tokens
    # before any reply or JSON plan is written. false (default) sends chat_template_kwargs.enable_thinking=false with every
    # request; true lets the model think. A role with an `llm_reasoning` entry overrides this for its own requests. Applied live by Reload system. Ollama ignores it (use its own `think` setting).
    thinking: bool = Field(
        default=False,
        description="Local provider: let the model think before it answers (Qwen3 style). Off is faster and keeps the planner's JSON inside max_tokens. Sent as chat_template_kwargs.enable_thinking on every request.",
    )
    temperature: float = Field(default=0.7)
    max_tokens: int = Field(default=2048)
    timeout: float = Field(default=30.0)
    max_retries: int = Field(default=3)
    retry_backoff: float = Field(default=2.0)
    # Fallback price (USD per million tokens) for any model of this provider without its own entry in
    # `llm_pricing`. Both unset = unknown, unless the gateway reports the cost itself.
    cost_per_million_input: float | None = Field(default=None, ge=0)
    cost_per_million_output: float | None = Field(default=None, ge=0)
    extra: dict[str, Any] = Field(default_factory=dict)
